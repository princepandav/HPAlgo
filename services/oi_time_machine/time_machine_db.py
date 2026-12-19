# -*- coding: utf-8 -*-
"""
DuckDB Persistence Layer for the Multi-Expiry OI Time Machine.

Stores every multi-expiry chain snapshot (Weekly + Monthly + Quarterly, all strikes),
historical backfill watermarks, and strike state machine transitions in a fast
columnar DuckDB file so past-to-current OI, Spot, and Option Price history survives
restarts and contract expiries.
"""

from __future__ import annotations

import os
import threading
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Tuple
from zoneinfo import ZoneInfo

import duckdb
import pandas as pd

from .models import ExpirySlot, ExpiryTier, StateTransitionEvent

IST = ZoneInfo("Asia/Kolkata")

INTERVAL_SECONDS: Dict[str, int] = {
    "1m": 60,
    "3m": 180,
    "5m": 300,
    "10m": 600,
    "15m": 900,
    "30m": 1800,
    "1h": 3600,
}


def _to_epoch_sec(ts: datetime) -> int:
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=IST)
    return int(ts.timestamp())


def _from_epoch_sec(sec: int) -> datetime:
    return datetime.fromtimestamp(int(sec), tz=IST)


class OITimeMachineDB:
    """Thread-safe DuckDB backend for OI Time Machine snapshots & state transitions."""

    def __init__(self, db_path: str) -> None:
        self.db_path = db_path
        db_dir = os.path.dirname(os.path.abspath(db_path))
        if db_dir:
            os.makedirs(db_dir, exist_ok=True)
        self._lock = threading.RLock()
        self._init_schema()

    @contextmanager
    def _connect(self, max_retries: int = 5, retry_delay: float = 0.15):
        import time

        conn = None
        last_err: Optional[Exception] = None
        for attempt in range(max_retries):
            self._lock.acquire()
            try:
                conn = duckdb.connect(self.db_path)
                break
            except (duckdb.Error, OSError) as exc:
                last_err = exc
                self._lock.release()
                if attempt < max_retries - 1:
                    time.sleep(retry_delay * (attempt + 1))
        if conn is None:
            raise last_err or RuntimeError("Failed to connect to OI Time Machine DuckDB")
        try:
            yield conn
        finally:
            try:
                conn.close()
            finally:
                self._lock.release()

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS oi_snapshots (
                    ts BIGINT NOT NULL,
                    trading_date VARCHAR NOT NULL,
                    underlying VARCHAR NOT NULL,
                    exchange VARCHAR NOT NULL,
                    expiry VARCHAR NOT NULL,
                    expiry_tier VARCHAR NOT NULL,
                    dte INTEGER NOT NULL,
                    strike DOUBLE NOT NULL,
                    spot_price DOUBLE NOT NULL,
                    fut_price DOUBLE NOT NULL,
                    ce_symbol VARCHAR,
                    pe_symbol VARCHAR,
                    ce_oi BIGINT DEFAULT 0,
                    pe_oi BIGINT DEFAULT 0,
                    ce_ltp DOUBLE DEFAULT 0,
                    pe_ltp DOUBLE DEFAULT 0,
                    ce_vol BIGINT DEFAULT 0,
                    pe_vol BIGINT DEFAULT 0,
                    ce_bid DOUBLE DEFAULT 0,
                    ce_ask DOUBLE DEFAULT 0,
                    pe_bid DOUBLE DEFAULT 0,
                    pe_ask DOUBLE DEFAULT 0,
                    ce_iv DOUBLE DEFAULT 0,
                    pe_iv DOUBLE DEFAULT 0,
                    ce_delta DOUBLE DEFAULT 0,
                    pe_delta DOUBLE DEFAULT 0,
                    ce_gamma DOUBLE DEFAULT 0,
                    pe_gamma DOUBLE DEFAULT 0,
                    lotsize INTEGER DEFAULT 1,
                    PRIMARY KEY (ts, underlying, expiry, strike)
                )
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_oi_snap_lookup
                ON oi_snapshots (underlying, ts, expiry, strike)
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_oi_snap_strike
                ON oi_snapshots (underlying, expiry, strike, ts)
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS strike_state_transitions (
                    ts BIGINT NOT NULL,
                    underlying VARCHAR NOT NULL,
                    expiry VARCHAR NOT NULL,
                    expiry_tier VARCHAR NOT NULL,
                    strike DOUBLE NOT NULL,
                    option_type VARCHAR NOT NULL,
                    prev_state VARCHAR NOT NULL,
                    new_state VARCHAR NOT NULL,
                    spot_price DOUBLE NOT NULL,
                    option_price DOUBLE NOT NULL,
                    oi BIGINT NOT NULL,
                    delta_oi DOUBLE NOT NULL,
                    delta_price DOUBLE NOT NULL,
                    seller_purity DOUBLE NOT NULL,
                    seated_capital_cr DOUBLE NOT NULL,
                    reason VARCHAR
                )
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_transitions_lookup
                ON strike_state_transitions (underlying, ts DESC)
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS backfill_ledger (
                    symbol VARCHAR NOT NULL,
                    exchange VARCHAR NOT NULL,
                    interval VARCHAR NOT NULL,
                    last_ts BIGINT NOT NULL,
                    row_count INTEGER NOT NULL,
                    updated_at BIGINT NOT NULL,
                    first_ts BIGINT DEFAULT 0,
                    PRIMARY KEY (symbol, exchange, interval)
                )
            """)
            conn.execute(
                "ALTER TABLE backfill_ledger ADD COLUMN IF NOT EXISTS first_ts BIGINT DEFAULT 0"
            )
            conn.execute("""
                CREATE TABLE IF NOT EXISTS spot_candles (
                    ts BIGINT NOT NULL,
                    interval VARCHAR NOT NULL,
                    trading_date VARCHAR NOT NULL,
                    underlying VARCHAR NOT NULL,
                    exchange VARCHAR NOT NULL,
                    open DOUBLE NOT NULL,
                    high DOUBLE NOT NULL,
                    low DOUBLE NOT NULL,
                    close DOUBLE NOT NULL,
                    volume BIGINT DEFAULT 0,
                    PRIMARY KEY (ts, interval, underlying)
                )
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_spot_candles_lookup
                ON spot_candles (underlying, interval, ts)
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS expiry_day_cache (
                    underlying VARCHAR NOT NULL,
                    expiry VARCHAR NOT NULL,
                    interval VARCHAR NOT NULL,
                    trading_date VARCHAR NOT NULL,
                    bar_count INTEGER DEFAULT 0,
                    strike_count INTEGER DEFAULT 0,
                    covered_from_ts BIGINT DEFAULT 0,
                    covered_to_ts BIGINT DEFAULT 0,
                    is_complete BOOLEAN DEFAULT FALSE,
                    history_bootstrapped BOOLEAN DEFAULT FALSE,
                    exhausted_left BOOLEAN DEFAULT FALSE,
                    updated_at BIGINT NOT NULL,
                    PRIMARY KEY (underlying, expiry, interval, trading_date)
                )
            """)
            conn.execute(
                "ALTER TABLE expiry_day_cache ADD COLUMN IF NOT EXISTS history_bootstrapped BOOLEAN DEFAULT FALSE"
            )
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_expiry_day_cache_lookup
                ON expiry_day_cache (underlying, expiry, interval, trading_date)
            """)

    # ------------------------------------------------------------------
    # Write Operations
    # ------------------------------------------------------------------

    def save_chain_snapshot(
        self,
        *,
        timestamp: datetime,
        underlying: str,
        exchange: str,
        spot_price: float,
        fut_prices: Dict[str, float],
        expiry_slots: List[ExpirySlot],
        chains_by_expiry: Dict[str, List[Dict[str, Any]]],
    ) -> int:
        """Persist an entire multi-expiry snapshot in a single DuckDB transaction."""
        ts_sec = _to_epoch_sec(timestamp)
        t_date = (timestamp.astimezone(IST) if timestamp.tzinfo else timestamp).strftime("%Y-%m-%d")
        slot_by_exp = {s.expiry: s for s in expiry_slots}

        rows: List[Tuple[Any, ...]] = []
        for expiry, chain in chains_by_expiry.items():
            slot = slot_by_exp.get(expiry)
            tier = slot.tier.value if slot else ExpiryTier.WEEKLY.value
            dte = int(slot.dte) if slot else 0
            fut_p = float(fut_prices.get(expiry, 0.0) or (slot.forward_price if slot else 0.0) or 0.0)
            for item in chain:
                strike = float(item.get("strike") or 0.0)
                if strike <= 0:
                    continue
                ce = item.get("ce") or {}
                pe = item.get("pe") or {}
                lotsize = int(ce.get("lotsize") or pe.get("lotsize") or (slot.lot_size if slot else 1) or 1)
                rows.append(
                    (
                        ts_sec,
                        t_date,
                        underlying.upper(),
                        exchange.upper(),
                        expiry,
                        tier,
                        dte,
                        strike,
                        float(spot_price),
                        fut_p,
                        str(ce.get("symbol") or ""),
                        str(pe.get("symbol") or ""),
                        int(float(ce.get("oi") or 0)),
                        int(float(pe.get("oi") or 0)),
                        float(ce.get("ltp") or 0.0),
                        float(pe.get("ltp") or 0.0),
                        int(float(ce.get("volume") or 0)),
                        int(float(pe.get("volume") or 0)),
                        float(ce.get("bid") or 0.0),
                        float(ce.get("ask") or 0.0),
                        float(pe.get("bid") or 0.0),
                        float(pe.get("ask") or 0.0),
                        float(ce.get("iv") or 0.0),
                        float(pe.get("iv") or 0.0),
                        float(ce.get("delta") or 0.0),
                        float(pe.get("delta") or 0.0),
                        float(ce.get("gamma") or 0.0),
                        float(pe.get("gamma") or 0.0),
                        lotsize,
                    )
                )

        if not rows:
            return 0

        df = pd.DataFrame(
            rows,
            columns=[
                "ts",
                "trading_date",
                "underlying",
                "exchange",
                "expiry",
                "expiry_tier",
                "dte",
                "strike",
                "spot_price",
                "fut_price",
                "ce_symbol",
                "pe_symbol",
                "ce_oi",
                "pe_oi",
                "ce_ltp",
                "pe_ltp",
                "ce_vol",
                "pe_vol",
                "ce_bid",
                "ce_ask",
                "pe_bid",
                "pe_ask",
                "ce_iv",
                "pe_iv",
                "ce_delta",
                "pe_delta",
                "ce_gamma",
                "pe_gamma",
                "lotsize",
            ],
        )

        with self._connect() as conn:
            conn.register("_tmp_snap_df", df)
            conn.execute("""
                INSERT INTO oi_snapshots SELECT * FROM _tmp_snap_df
                ON CONFLICT (ts, underlying, expiry, strike) DO UPDATE SET
                    spot_price = CASE WHEN excluded.spot_price > 0 THEN excluded.spot_price ELSE oi_snapshots.spot_price END,
                    fut_price = CASE WHEN excluded.fut_price > 0 THEN excluded.fut_price ELSE oi_snapshots.fut_price END,
                    ce_symbol = CASE WHEN excluded.ce_symbol <> '' THEN excluded.ce_symbol ELSE oi_snapshots.ce_symbol END,
                    pe_symbol = CASE WHEN excluded.pe_symbol <> '' THEN excluded.pe_symbol ELSE oi_snapshots.pe_symbol END,
                    ce_oi = CASE WHEN excluded.ce_oi > 0 OR oi_snapshots.ce_oi = 0 THEN excluded.ce_oi ELSE oi_snapshots.ce_oi END,
                    pe_oi = CASE WHEN excluded.pe_oi > 0 OR oi_snapshots.pe_oi = 0 THEN excluded.pe_oi ELSE oi_snapshots.pe_oi END,
                    ce_ltp = CASE WHEN excluded.ce_ltp > 0 OR oi_snapshots.ce_ltp = 0 THEN excluded.ce_ltp ELSE oi_snapshots.ce_ltp END,
                    pe_ltp = CASE WHEN excluded.pe_ltp > 0 OR oi_snapshots.pe_ltp = 0 THEN excluded.pe_ltp ELSE oi_snapshots.pe_ltp END,
                    ce_vol = CASE WHEN excluded.ce_vol > 0 OR oi_snapshots.ce_vol = 0 THEN excluded.ce_vol ELSE oi_snapshots.ce_vol END,
                    pe_vol = CASE WHEN excluded.pe_vol > 0 OR oi_snapshots.pe_vol = 0 THEN excluded.pe_vol ELSE oi_snapshots.pe_vol END,
                    ce_bid = CASE WHEN excluded.ce_bid > 0 THEN excluded.ce_bid ELSE oi_snapshots.ce_bid END,
                    ce_ask = CASE WHEN excluded.ce_ask > 0 THEN excluded.ce_ask ELSE oi_snapshots.ce_ask END,
                    pe_bid = CASE WHEN excluded.pe_bid > 0 THEN excluded.pe_bid ELSE oi_snapshots.pe_bid END,
                    pe_ask = CASE WHEN excluded.pe_ask > 0 THEN excluded.pe_ask ELSE oi_snapshots.pe_ask END,
                    ce_iv = CASE WHEN excluded.ce_iv > 0 THEN excluded.ce_iv ELSE oi_snapshots.ce_iv END,
                    pe_iv = CASE WHEN excluded.pe_iv > 0 THEN excluded.pe_iv ELSE oi_snapshots.pe_iv END,
                    ce_delta = CASE WHEN excluded.ce_delta <> 0 THEN excluded.ce_delta ELSE oi_snapshots.ce_delta END,
                    pe_delta = CASE WHEN excluded.pe_delta <> 0 THEN excluded.pe_delta ELSE oi_snapshots.pe_delta END,
                    ce_gamma = CASE WHEN excluded.ce_gamma <> 0 THEN excluded.ce_gamma ELSE oi_snapshots.ce_gamma END,
                    pe_gamma = CASE WHEN excluded.pe_gamma <> 0 THEN excluded.pe_gamma ELSE oi_snapshots.pe_gamma END,
                    lotsize = CASE WHEN excluded.lotsize > 1 THEN excluded.lotsize ELSE oi_snapshots.lotsize END
            """)
            conn.unregister("_tmp_snap_df")
        return len(rows)

    def save_transitions(self, events: Iterable[StateTransitionEvent]) -> int:
        event_list = list(events)
        if not event_list:
            return 0
        rows = [
            (
                _to_epoch_sec(ev.timestamp),
                ev.underlying.upper(),
                ev.expiry,
                ev.expiry_tier,
                float(ev.strike),
                ev.option_type,
                ev.prev_state,
                ev.new_state,
                float(ev.spot_price),
                float(ev.option_price),
                int(float(ev.oi)),
                float(ev.delta_oi),
                float(ev.delta_price),
                float(ev.seller_purity),
                float(ev.seated_capital_cr),
                ev.reason,
            )
            for ev in event_list
        ]
        with self._connect() as conn:
            conn.executemany(
                """
                INSERT INTO strike_state_transitions (
                    ts, underlying, expiry, expiry_tier, strike, option_type,
                    prev_state, new_state, spot_price, option_price, oi,
                    delta_oi, delta_price, seller_purity, seated_capital_cr, reason
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )
        return len(rows)

    def upsert_backfill_watermark(
        self,
        symbol: str,
        exchange: str,
        interval: str,
        last_ts: int,
        row_count: int,
        first_ts: int = 0,
    ) -> None:
        now_sec = _to_epoch_sec(datetime.now(IST))
        sym_u = symbol.upper()
        ex_u = exchange.upper()
        with self._connect() as conn:
            existing = conn.execute(
                "SELECT first_ts, last_ts, row_count FROM backfill_ledger WHERE symbol = ? AND exchange = ? AND interval = ?",
                [sym_u, ex_u, interval],
            ).fetchone()
            merged_first = int(first_ts or last_ts)
            merged_last = int(last_ts)
            merged_cnt = int(row_count)
            if existing:
                old_first, old_last, old_cnt = existing
                if old_first and old_first > 0:
                    merged_first = min(int(old_first), merged_first)
                merged_last = max(int(old_last or 0), merged_last)
                merged_cnt = max(int(old_cnt or 0), merged_cnt)
            conn.execute(
                """
                INSERT OR REPLACE INTO backfill_ledger (symbol, exchange, interval, last_ts, row_count, updated_at, first_ts)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                [sym_u, ex_u, interval, merged_last, merged_cnt, now_sec, merged_first],
            )

    def get_backfill_watermark(self, symbol: str, exchange: str, interval: str) -> Optional[int]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT last_ts FROM backfill_ledger WHERE symbol = ? AND exchange = ? AND interval = ?",
                [symbol.upper(), exchange.upper(), interval],
            ).fetchone()
            return int(row[0]) if row else None

    def get_backfill_range(
        self, symbol: str, exchange: str, interval: str
    ) -> Optional[Tuple[int, int]]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT first_ts, last_ts FROM backfill_ledger WHERE symbol = ? AND exchange = ? AND interval = ?",
                [symbol.upper(), exchange.upper(), interval],
            ).fetchone()
            if not row or row[1] is None:
                return None
            return int(row[0] or 0), int(row[1])

    # ------------------------------------------------------------------
    # Time-Travel & Replay Queries
    # ------------------------------------------------------------------

    def list_timestamps(
        self,
        underlying: str,
        *,
        expiry: Optional[str] = None,
        trading_date: Optional[str] = None,
        limit: int = 500,
    ) -> List[Dict[str, Any]]:
        """Return available snapshot timestamps (ascending) for time-machine scrubbing."""
        u = underlying.upper()
        clauses = ["underlying = ?"]
        params: List[Any] = [u]
        if expiry:
            clauses.append("expiry = ?")
            params.append(expiry.strip().upper())
        if trading_date:
            clauses.append("trading_date = ?")
            params.append(trading_date)
        params.append(int(limit))
        sql = f"""
            SELECT ts, MAX(spot_price) AS spot, COUNT(DISTINCT expiry) AS expiries, COUNT(*) AS rows
            FROM oi_snapshots
            WHERE {' AND '.join(clauses)}
            GROUP BY ts
            ORDER BY ts DESC
            LIMIT ?
        """
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()

        out = [
            {
                "ts": int(r[0]),
                "iso": _from_epoch_sec(int(r[0])).isoformat(),
                "label": _from_epoch_sec(int(r[0])).strftime("%d-%b %H:%M:%S"),
                "spot_price": float(r[1]),
                "expiries": int(r[2]),
                "strike_rows": int(r[3]),
            }
            for r in reversed(rows)
        ]
        return out

    def load_frames_in_range(
        self,
        underlying: str,
        *,
        start_ts: Optional[int] = None,
        end_ts: Optional[int] = None,
        trading_date: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """
        Load ordered snapshot frames from DuckDB to hydrate or replay the State Machine.
        Each returned frame dict has:
          timestamp, spot_price, fut_prices, expiry_slots, chains_by_expiry
        """
        u = underlying.upper()
        clauses = ["underlying = ?"]
        params: List[Any] = [u]
        if start_ts is not None:
            clauses.append("ts >= ?")
            params.append(int(start_ts))
        if end_ts is not None:
            clauses.append("ts <= ?")
            params.append(int(end_ts))
        if trading_date:
            clauses.append("trading_date = ?")
            params.append(trading_date)

        sql = f"""
            SELECT *
            FROM oi_snapshots
            WHERE {' AND '.join(clauses)}
            ORDER BY ts ASC, dte ASC, strike ASC
        """
        with self._connect() as conn:
            df = conn.execute(sql, params).fetchdf()

        if df.empty:
            return []

        frames: List[Dict[str, Any]] = []
        for ts_val, grp in df.groupby("ts", sort=True):
            ts_dt = _from_epoch_sec(int(ts_val))
            spot_price = float(grp["spot_price"].max())
            fut_prices: Dict[str, float] = {}
            chains_by_expiry: Dict[str, List[Dict[str, Any]]] = {}
            slots: List[ExpirySlot] = []

            for exp, egrp in grp.groupby("expiry", sort=False):
                first = egrp.iloc[0]
                tier_str = str(first["expiry_tier"] or "WEEKLY")
                try:
                    tier = ExpiryTier(tier_str)
                except ValueError:
                    tier = ExpiryTier.WEEKLY
                exp_dt = datetime.strptime(str(exp), "%d%b%y").date() if len(str(exp)) == 7 else ts_dt.date()
                slots.append(
                    ExpirySlot(
                        expiry=str(exp),
                        expiry_db=exp_dt.strftime("%d-%b-%y").upper(),
                        expiry_date=exp_dt,
                        tier=tier,
                        roles=[tier.value],
                        dte=int(first["dte"]),
                        lot_size=int(first["lotsize"] or 1),
                        forward_price=float(first["fut_price"] or spot_price),
                    )
                )
                fut_prices[str(exp)] = float(first["fut_price"] or 0.0)
                chain_rows: List[Dict[str, Any]] = []
                for row in egrp.itertuples(index=False):
                    chain_rows.append(
                        {
                            "strike": float(row.strike),
                            "ce": {
                                "symbol": row.ce_symbol,
                                "oi": int(row.ce_oi),
                                "ltp": float(row.ce_ltp),
                                "volume": int(row.ce_vol),
                                "bid": float(row.ce_bid),
                                "ask": float(row.ce_ask),
                                "iv": float(row.ce_iv),
                                "delta": float(row.ce_delta),
                                "gamma": float(row.ce_gamma),
                                "lotsize": int(row.lotsize),
                            },
                            "pe": {
                                "symbol": row.pe_symbol,
                                "oi": int(row.pe_oi),
                                "ltp": float(row.pe_ltp),
                                "volume": int(row.pe_vol),
                                "bid": float(row.pe_bid),
                                "ask": float(row.pe_ask),
                                "iv": float(row.pe_iv),
                                "delta": float(row.pe_delta),
                                "gamma": float(row.pe_gamma),
                                "lotsize": int(row.lotsize),
                            },
                        }
                    )
                chains_by_expiry[str(exp)] = chain_rows

            slots.sort(key=lambda s: s.dte)
            frames.append(
                {
                    "timestamp": ts_dt,
                    "spot_price": spot_price,
                    "fut_prices": fut_prices,
                    "expiry_slots": slots,
                    "chains_by_expiry": chains_by_expiry,
                }
            )
        return frames

    def get_strike_timeline(
        self,
        underlying: str,
        strike: float,
        expiry: Optional[str] = None,
        limit: int = 1000,
    ) -> List[Dict[str, Any]]:
        """Return historical time-series of (ts, spot, opt_price, oi, vol, iv) for a strike."""
        u = underlying.upper()
        clauses = ["underlying = ?", "strike = ?"]
        params: List[Any] = [u, float(strike)]
        if expiry:
            clauses.append("expiry = ?")
            params.append(expiry.upper())

        sql = f"""
            SELECT ts, expiry, expiry_tier, dte, spot_price, fut_price,
                   ce_oi, pe_oi, ce_ltp, pe_ltp, ce_vol, pe_vol, ce_iv, pe_iv, ce_delta, pe_delta
            FROM oi_snapshots
            WHERE {' AND '.join(clauses)}
            ORDER BY ts DESC
            LIMIT ?
        """
        params.append(int(limit))
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()

        return [
            {
                "ts": int(r[0]),
                "iso": _from_epoch_sec(int(r[0])).isoformat(),
                "label": _from_epoch_sec(int(r[0])).strftime("%d-%b %H:%M"),
                "expiry": r[1],
                "expiry_tier": r[2],
                "dte": int(r[3]),
                "spot_price": float(r[4]),
                "fut_price": float(r[5]),
                "ce_oi": int(r[6]),
                "pe_oi": int(r[7]),
                "ce_ltp": float(r[8]),
                "pe_ltp": float(r[9]),
                "ce_vol": int(r[10]),
                "pe_vol": int(r[11]),
                "ce_iv": float(r[12]),
                "pe_iv": float(r[13]),
                "ce_delta": float(r[14]),
                "pe_delta": float(r[15]),
            }
            for r in reversed(rows)
        ]

    def get_transitions(
        self,
        underlying: str,
        *,
        expiry: Optional[str] = None,
        strike: Optional[float] = None,
        limit: int = 200,
    ) -> List[Dict[str, Any]]:
        clauses = ["underlying = ?"]
        params: List[Any] = [underlying.upper()]
        if expiry:
            clauses.append("expiry = ?")
            params.append(expiry.upper())
        if strike is not None:
            clauses.append("strike = ?")
            params.append(float(strike))

        sql = f"""
            SELECT ts, underlying, expiry, expiry_tier, strike, option_type,
                   prev_state, new_state, spot_price, option_price, oi,
                   delta_oi, delta_price, seller_purity, seated_capital_cr, reason
            FROM strike_state_transitions
            WHERE {' AND '.join(clauses)}
            ORDER BY ts DESC
            LIMIT ?
        """
        params.append(int(limit))
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()

        return [
            {
                "ts": int(r[0]),
                "iso": _from_epoch_sec(int(r[0])).isoformat(),
                "label": _from_epoch_sec(int(r[0])).strftime("%d-%b %H:%M:%S"),
                "underlying": r[1],
                "expiry": r[2],
                "expiry_tier": r[3],
                "strike": float(r[4]),
                "option_type": r[5],
                "prev_state": r[6],
                "new_state": r[7],
                "spot_price": float(r[8]),
                "option_price": float(r[9]),
                "oi": int(r[10]),
                "delta_oi": float(r[11]),
                "delta_price": float(r[12]),
                "seller_purity": float(r[13]),
                "seated_capital_cr": float(r[14]),
                "reason": r[15],
            }
            for r in rows
        ]

    # ------------------------------------------------------------------
    # Spot OHLC Candles & 1m / 3m Per-Candle Strike Change OI
    # ------------------------------------------------------------------

    @staticmethod
    def _parse_expiry_date(exp: str) -> Optional[datetime]:
        try:
            return datetime.strptime(str(exp).strip().upper(), "%d%b%y")
        except (TypeError, ValueError):
            return None

    def save_spot_candles(
        self,
        *,
        underlying: str,
        exchange: str,
        interval: str,
        spot_df: pd.DataFrame,
    ) -> int:
        """Persist Spot OHLC bars from OpenAlgo history into DuckDB spot_candles."""
        if spot_df is None or spot_df.empty:
            return 0
        u = underlying.upper()
        ex = exchange.upper()
        ivl = str(interval).strip()
        rows: List[Tuple[Any, ...]] = []
        for rec in spot_df.itertuples(index=False):
            ts_val = getattr(rec, "timestamp", None)
            if ts_val is None:
                continue
            ts_dt = ts_val.to_pydatetime() if hasattr(ts_val, "to_pydatetime") else ts_val
            if ts_dt.tzinfo is None:
                ts_dt = ts_dt.replace(tzinfo=IST)
            else:
                ts_dt = ts_dt.astimezone(IST)
            ts_sec = int(ts_dt.timestamp())
            t_date = ts_dt.strftime("%Y-%m-%d")
            o = float(getattr(rec, "open", 0.0) or 0.0)
            h = float(getattr(rec, "high", o) or o)
            lo = float(getattr(rec, "low", o) or o)
            c = float(getattr(rec, "close", o) or o)
            v = int(float(getattr(rec, "volume", 0) or 0))
            if c <= 0:
                continue
            rows.append((ts_sec, ivl, t_date, u, ex, o or c, h or c, lo or c, c, v))

        if not rows:
            return 0
        df = pd.DataFrame(
            rows,
            columns=[
                "ts",
                "interval",
                "trading_date",
                "underlying",
                "exchange",
                "open",
                "high",
                "low",
                "close",
                "volume",
            ],
        )
        with self._connect() as conn:
            conn.register("_tmp_spot_df", df)
            conn.execute("INSERT OR REPLACE INTO spot_candles SELECT * FROM _tmp_spot_df")
            conn.unregister("_tmp_spot_df")
        return len(rows)

    def upsert_live_spot_tick(
        self,
        *,
        timestamp: datetime,
        underlying: str,
        exchange: str,
        spot_price: float,
        intervals: Tuple[str, ...] = ("1m", "3m"),
    ) -> None:
        """Update forming 1m / 3m live Spot candles inside DuckDB from a Spot quote."""
        if spot_price <= 0:
            return
        ts_ist = timestamp.astimezone(IST) if timestamp.tzinfo else timestamp.replace(tzinfo=IST)
        ts_sec = int(ts_ist.timestamp())
        t_date = ts_ist.strftime("%Y-%m-%d")
        u = underlying.upper()
        ex = exchange.upper()

        with self._connect() as conn:
            for ivl in intervals:
                step = INTERVAL_SECONDS.get(ivl)
                if not step:
                    continue
                bucket_ts = (ts_sec // step) * step
                existing = conn.execute(
                    """
                    SELECT open, high, low, volume
                    FROM spot_candles
                    WHERE ts = ? AND interval = ? AND underlying = ?
                    """,
                    [bucket_ts, ivl, u],
                ).fetchone()
                if existing:
                    o = float(existing[0])
                    h = max(float(existing[1]), float(spot_price))
                    lo = min(float(existing[2]), float(spot_price))
                    v = int(existing[3] or 0)
                else:
                    o = h = lo = float(spot_price)
                    v = 0
                conn.execute(
                    """
                    INSERT OR REPLACE INTO spot_candles
                    (ts, interval, trading_date, underlying, exchange, open, high, low, close, volume)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [bucket_ts, ivl, t_date, u, ex, o, h, lo, float(spot_price), v],
                )

    def get_latest_spot_candle_ts(self, underlying: str, interval: str = "3m") -> Optional[int]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT MAX(ts) FROM spot_candles WHERE underlying = ? AND interval = ?",
                [underlying.upper(), interval],
            ).fetchone()
            return int(row[0]) if row and row[0] is not None else None

    def get_spot_candles(
        self,
        underlying: str,
        interval: str = "3m",
        *,
        trading_date: Optional[str] = None,
        limit: int = 360,
    ) -> List[Dict[str, Any]]:
        """
        Return ascending Spot OHLC candles for `interval` (`1m`/`3m`), merging live ticks
        from `oi_snapshots` and falling back to 1m->3m resampling when appropriate.
        """
        u = underlying.upper()
        ivl = str(interval or "3m").strip()
        step = INTERVAL_SECONDS.get(ivl, 180)

        with self._connect() as conn:
            if trading_date:
                rows = conn.execute(
                    """
                    SELECT ts, trading_date, open, high, low, close, volume
                    FROM spot_candles
                    WHERE underlying = ? AND interval = ? AND trading_date = ?
                    ORDER BY ts DESC
                    LIMIT ?
                    """,
                    [u, ivl, trading_date, int(limit)],
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT ts, trading_date, open, high, low, close, volume
                    FROM spot_candles
                    WHERE underlying = ? AND interval = ?
                    ORDER BY ts DESC
                    LIMIT ?
                    """,
                    [u, ivl, int(limit)],
                ).fetchall()

            # Resample from 1m if 3m (or larger) wasn't stored directly
            if not rows and ivl != "1m" and step > 60:
                m1_limit = int(limit) * max(1, step // 60)
                if trading_date:
                    m1_rows = conn.execute(
                        """
                        SELECT ts, trading_date, open, high, low, close, volume
                        FROM spot_candles
                        WHERE underlying = ? AND interval = '1m' AND trading_date = ?
                        ORDER BY ts DESC
                        LIMIT ?
                        """,
                        [u, trading_date, m1_limit],
                    ).fetchall()
                else:
                    m1_rows = conn.execute(
                        """
                        SELECT ts, trading_date, open, high, low, close, volume
                        FROM spot_candles
                        WHERE underlying = ? AND interval = '1m'
                        ORDER BY ts DESC
                        LIMIT ?
                        """,
                        [u, m1_limit],
                    ).fetchall()
                buckets: Dict[int, Dict[str, Any]] = {}
                for ts_v, td, o, h, lo, c, v in reversed(m1_rows):
                    b = (int(ts_v) // step) * step
                    if b not in buckets:
                        buckets[b] = {
                            "ts": b,
                            "trading_date": td,
                            "open": float(o),
                            "high": float(h),
                            "low": float(lo),
                            "close": float(c),
                            "volume": int(v or 0),
                        }
                    else:
                        cur = buckets[b]
                        cur["high"] = max(cur["high"], float(h))
                        cur["low"] = min(cur["low"], float(lo))
                        cur["close"] = float(c)
                        cur["volume"] += int(v or 0)
                candles_map = buckets
            else:
                candles_map = {
                    int(r[0]): {
                        "ts": int(r[0]),
                        "trading_date": r[1],
                        "open": float(r[2]),
                        "high": float(r[3]),
                        "low": float(r[4]),
                        "close": float(r[5]),
                        "volume": int(r[6] or 0),
                    }
                    for r in reversed(rows)
                }

            # Overlay snapshot spot prices so forming / synthetic candles are always visible
            min_ts = min(candles_map.keys()) if candles_map else 0
            if trading_date:
                snap_spot_rows = conn.execute(
                    """
                    SELECT DISTINCT ts, trading_date, spot_price
                    FROM oi_snapshots
                    WHERE underlying = ? AND trading_date = ? AND spot_price > 0
                    ORDER BY ts ASC
                    """,
                    [u, trading_date],
                ).fetchall()
            elif min_ts > 0:
                latest_candle_day_start = min_ts
                snap_spot_rows = conn.execute(
                    """
                    SELECT DISTINCT ts, trading_date, spot_price
                    FROM oi_snapshots
                    WHERE underlying = ? AND ts >= ? AND spot_price > 0
                    ORDER BY ts ASC
                    """,
                    [u, latest_candle_day_start],
                ).fetchall()
            else:
                snap_spot_rows = conn.execute(
                    """
                    SELECT DISTINCT ts, trading_date, spot_price
                    FROM oi_snapshots
                    WHERE underlying = ? AND spot_price > 0
                    ORDER BY ts ASC
                    """,
                    [u],
                ).fetchall()

        for ts_v, td, sp in snap_spot_rows:
            b = (int(ts_v) // step) * step
            sp_f = float(sp)
            if b not in candles_map:
                candles_map[b] = {
                    "ts": b,
                    "trading_date": td,
                    "open": sp_f,
                    "high": sp_f,
                    "low": sp_f,
                    "close": sp_f,
                    "volume": 0,
                }
            else:
                cur = candles_map[b]
                cur["high"] = max(cur["high"], sp_f)
                cur["low"] = min(cur["low"], sp_f)
                cur["close"] = sp_f

        ordered = sorted(candles_map.values(), key=lambda x: x["ts"])[-int(limit) :]
        for item in ordered:
            dt_ist = _from_epoch_sec(item["ts"])
            item["iso"] = dt_ist.isoformat()
            item["label"] = dt_ist.strftime("%d-%b %H:%M")
            item["time_only"] = dt_ist.strftime("%H:%M")
        return ordered

    def get_chart_bundle(
        self,
        underlying: str,
        *,
        interval: str = "3m",
        expiry_tier: str = "CURRENT",
        target_expiry: Optional[str] = None,
        bars_limit: int = 300,
        churn_neutral_ratio: float = 1.25,
        churn_penalty_slope: float = 0.45,
    ) -> Dict[str, Any]:
        """
        Build synchronized `1m` / `3m` Spot OHLC candles alongside every strike's
        Total OI, Session Change OI, Candle Bar ΔOI, and Seller-Seated OI for each candle bucket.
        Defaults to strict CURRENT expiry (`target_expiry` or nearest active expiry >= day).
        """
        u = underlying.upper()
        ivl = str(interval or "3m").strip()
        step = INTERVAL_SECONDS.get(ivl, 180)
        tier_filter = (expiry_tier or "CURRENT").strip().upper()
        target_exp_u = target_expiry.strip().upper() if target_expiry else None

        candles = self.get_spot_candles(u, ivl, limit=bars_limit)
        candle_by_ts: Dict[int, Dict[str, Any]] = {c["ts"]: c for c in candles}

        min_visible_ts = candles[0]["ts"] if candles else 0
        # Load 1 extra prior trading day (if present) so Day Change OI baseline uses prior close
        with self._connect() as conn:
            if min_visible_ts > 0:
                prior_day_row = conn.execute(
                    """
                    SELECT trading_date
                    FROM oi_snapshots
                    WHERE underlying = ? AND ts < ?
                    ORDER BY ts DESC
                    LIMIT 1
                    """,
                    [u, min_visible_ts],
                ).fetchone()
                if prior_day_row:
                    start_row = conn.execute(
                        "SELECT MIN(ts) FROM oi_snapshots WHERE underlying = ? AND trading_date = ?",
                        [u, prior_day_row[0]],
                    ).fetchone()
                    query_start = int(start_row[0]) if start_row and start_row[0] is not None else min_visible_ts
                else:
                    query_start = min_visible_ts
            else:
                query_start = 0

            clauses = ["underlying = ?", "ts >= ?"]
            params: List[Any] = [u, int(query_start)]
            if target_exp_u:
                clauses.append("expiry = ?")
                params.append(target_exp_u)
            elif tier_filter in ("WEEKLY", "MONTHLY", "QUARTERLY"):
                clauses.append("expiry_tier = ?")
                params.append(tier_filter)

            sql = f"""
                SELECT ts, trading_date, expiry, expiry_tier, dte, strike, spot_price,
                       ce_oi, pe_oi, ce_ltp, pe_ltp, ce_vol, pe_vol
                FROM oi_snapshots
                WHERE {' AND '.join(clauses)}
                ORDER BY ts ASC
            """
            snap_df = conn.execute(sql, params).fetchdf()

        if snap_df.empty:
            for c in candles:
                c.update(
                    {
                        "total_ce_oi": 0,
                        "total_pe_oi": 0,
                        "ce_chg_total": 0,
                        "pe_chg_total": 0,
                        "candle_ce_doi": 0,
                        "candle_pe_doi": 0,
                        "net_candle_doi": 0,
                        "has_oi": False,
                    }
                )
            return {
                "interval": ivl,
                "expiry_tier": tier_filter,
                "current_expiry": target_exp_u or "",
                "candles": candles,
                "strikes": [],
                "ladder_by_ts": {},
            }

        # Pre-parse expiry dates so expired contracts never carry across future trading days
        exp_dates: Dict[str, Optional[datetime]] = {
            str(e): self._parse_expiry_date(str(e)) for e in snap_df["expiry"].unique()
        }

        active_legs: Dict[Tuple[str, float], Dict[str, Any]] = {}
        day_base: Dict[Tuple[str, float], Tuple[int, int]] = {}
        prev_strike_oi: Dict[float, Tuple[int, int]] = {}
        prev_oi_ts: Optional[int] = None
        all_strikes: set[float] = set()
        ladder_by_ts: Dict[str, Dict[str, Any]] = {}

        current_day: Optional[str] = None
        last_bucket_ts: Optional[int] = None
        last_bucket_spot: float = 0.0
        resolved_current_expiry: str = target_exp_u or ""

        def _purity_adjusted(oi_val: int, vol_val: int) -> float:
            if oi_val <= 0:
                return 0.0
            churn = float(vol_val) / max(float(oi_val), 1.0)
            excess = max(0.0, churn - churn_neutral_ratio)
            ret = 1.0 / (1.0 + churn_penalty_slope * excess)
            return round(oi_val * max(0.15, ret), 1)

        def _flush_bucket(b_ts: int, b_day: str, b_spot: float) -> None:
            nonlocal resolved_current_expiry, prev_oi_ts
            if min_visible_ts > 0 and b_ts < min_visible_ts:
                return
            day_dt = datetime.strptime(b_day, "%Y-%m-%d").date() if b_day else _from_epoch_sec(b_ts).date()
            selected_exp: Optional[str] = target_exp_u
            if selected_exp is None and tier_filter == "CURRENT":
                eligible = []
                for (exp, _k), info in active_legs.items():
                    ed = exp_dates.get(exp)
                    if ed is not None and ed.date() < day_dt:
                        continue
                    eligible.append((ed.date() if ed else day_dt, info["dte"], exp))
                if eligible:
                    eligible.sort(key=lambda x: (x[0], x[1], x[2]))
                    selected_exp = eligible[0][2]
            if selected_exp:
                resolved_current_expiry = selected_exp

            by_strike: Dict[float, Dict[str, Any]] = {}
            tot_ce = 0
            tot_pe = 0
            tot_ce_chg = 0
            tot_pe_chg = 0
            tot_candle_ce_doi = 0
            tot_candle_pe_doi = 0

            for (exp, k), info in active_legs.items():
                ed = exp_dates.get(exp)
                if ed is not None and ed.date() < day_dt:
                    continue
                if selected_exp and exp != selected_exp:
                    continue
                all_strikes.add(k)
                base_ce, base_pe = day_base.get((exp, k), (info["ce_oi"], info["pe_oi"]))
                ce_oi = info["ce_oi"]
                pe_oi = info["pe_oi"]
                entry = by_strike.get(k)
                if entry is None:
                    entry = {
                        "ce_oi": 0,
                        "pe_oi": 0,
                        "ce_chg": 0,
                        "pe_chg": 0,
                        "seller_ce_oi": 0.0,
                        "seller_pe_oi": 0.0,
                        "ce_ltp": 0.0,
                        "pe_ltp": 0.0,
                        "_dte": 999999,
                    }
                    by_strike[k] = entry

                entry["ce_oi"] += ce_oi
                entry["pe_oi"] += pe_oi
                entry["ce_chg"] += ce_oi - base_ce
                entry["pe_chg"] += pe_oi - base_pe
                entry["seller_ce_oi"] += _purity_adjusted(ce_oi, info["ce_vol"])
                entry["seller_pe_oi"] += _purity_adjusted(pe_oi, info["pe_vol"])
                if info["dte"] < entry["_dte"]:
                    entry["_dte"] = info["dte"]
                    entry["ce_ltp"] = round(info["ce_ltp"], 2)
                    entry["pe_ltp"] = round(info["pe_ltp"], 2)

            if not by_strike:
                prev_strike_oi.clear()
                prev_oi_ts = None
                return

            is_contiguous = (
                bool(prev_strike_oi)
                and prev_oi_ts is not None
                and (b_ts - prev_oi_ts) == step
            )
            bar_doi_gap = prev_oi_ts is not None and (b_ts - prev_oi_ts) != step
            formatted_strikes: Dict[str, Dict[str, Any]] = {}
            for k, entry in by_strike.items():
                ce_oi = int(entry["ce_oi"])
                pe_oi = int(entry["pe_oi"])
                if is_contiguous and k in prev_strike_oi:
                    ce_bar_doi = ce_oi - prev_strike_oi[k][0]
                    pe_bar_doi = pe_oi - prev_strike_oi[k][1]
                else:
                    ce_bar_doi = 0
                    pe_bar_doi = 0
                prev_strike_oi[k] = (ce_oi, pe_oi)

                tot_ce += ce_oi
                tot_pe += pe_oi
                tot_ce_chg += int(entry["ce_chg"])
                tot_pe_chg += int(entry["pe_chg"])
                tot_candle_ce_doi += int(ce_bar_doi)
                tot_candle_pe_doi += int(pe_bar_doi)

                k_key = str(int(k)) if float(k).is_integer() else str(k)
                formatted_strikes[k_key] = {
                    "ce_oi": ce_oi,
                    "pe_oi": pe_oi,
                    "ce_chg": int(entry["ce_chg"]),
                    "pe_chg": int(entry["pe_chg"]),
                    "ce_bar_doi": int(ce_bar_doi),
                    "pe_bar_doi": int(pe_bar_doi),
                    "seller_ce_oi": round(entry["seller_ce_oi"], 1),
                    "seller_pe_oi": round(entry["seller_pe_oi"], 1),
                    "ce_ltp": entry["ce_ltp"],
                    "pe_ltp": entry["pe_ltp"],
                }

            use_spot = b_spot
            if b_ts in candle_by_ts:
                c = candle_by_ts[b_ts]
                use_spot = float(c["close"])
                c.update(
                    {
                        "total_ce_oi": tot_ce,
                        "total_pe_oi": tot_pe,
                        "ce_chg_total": tot_ce_chg,
                        "pe_chg_total": tot_pe_chg,
                        "candle_ce_doi": tot_candle_ce_doi,
                        "candle_pe_doi": tot_candle_pe_doi,
                        "net_candle_doi": tot_candle_pe_doi - tot_candle_ce_doi,
                        "has_oi": True,
                        "bar_doi_gap": bar_doi_gap,
                    }
                )
            else:
                dt_ist = _from_epoch_sec(b_ts)
                new_c = {
                    "ts": b_ts,
                    "trading_date": b_day,
                    "iso": dt_ist.isoformat(),
                    "label": dt_ist.strftime("%d-%b %H:%M"),
                    "time_only": dt_ist.strftime("%H:%M"),
                    "open": use_spot,
                    "high": use_spot,
                    "low": use_spot,
                    "close": use_spot,
                    "volume": 0,
                    "total_ce_oi": tot_ce,
                    "total_pe_oi": tot_pe,
                    "ce_chg_total": tot_ce_chg,
                    "pe_chg_total": tot_pe_chg,
                    "candle_ce_doi": tot_candle_ce_doi,
                    "candle_pe_doi": tot_candle_pe_doi,
                    "net_candle_doi": tot_candle_pe_doi - tot_candle_ce_doi,
                    "has_oi": True,
                    "bar_doi_gap": bar_doi_gap,
                }
                candle_by_ts[b_ts] = new_c
                candles.append(new_c)

            prev_oi_ts = b_ts

            atm_k = min(by_strike.keys(), key=lambda x: abs(x - use_spot)) if use_spot > 0 else 0.0
            dt_ist = _from_epoch_sec(b_ts)
            ladder_by_ts[str(b_ts)] = {
                "ts": b_ts,
                "label": dt_ist.strftime("%d-%b %H:%M"),
                "spot_price": round(use_spot, 2),
                "atm_strike": atm_k,
                "total_ce_oi": tot_ce,
                "total_pe_oi": tot_pe,
                "ce_chg_total": tot_ce_chg,
                "pe_chg_total": tot_pe_chg,
                "candle_ce_doi": tot_candle_ce_doi,
                "candle_pe_doi": tot_candle_pe_doi,
                "strikes": formatted_strikes,
            }

        last_day_for_flush = ""
        for row in snap_df.itertuples(index=False):
            ts_v = int(row.ts)
            t_day = str(row.trading_date)
            b_ts = (ts_v // step) * step

            if last_bucket_ts is not None and b_ts != last_bucket_ts:
                _flush_bucket(last_bucket_ts, last_day_for_flush, last_bucket_spot)

            if current_day != t_day:
                # Overnight carryover baseline from prior trading day closing OI (for Session ΔOI only)
                day_base = {
                    key: (vals["ce_oi"], vals["pe_oi"]) for key, vals in active_legs.items()
                }
                prev_strike_oi.clear()
                prev_oi_ts = None
                current_day = t_day

            key = (str(row.expiry), float(row.strike))
            ce_oi = int(row.ce_oi or 0)
            pe_oi = int(row.pe_oi or 0)
            if key not in day_base:
                day_base[key] = (ce_oi, pe_oi)
            active_legs[key] = {
                "ce_oi": ce_oi,
                "pe_oi": pe_oi,
                "ce_vol": int(row.ce_vol or 0),
                "pe_vol": int(row.pe_vol or 0),
                "ce_ltp": float(row.ce_ltp or 0.0),
                "pe_ltp": float(row.pe_ltp or 0.0),
                "dte": int(row.dte or 0),
            }
            last_bucket_ts = b_ts
            last_day_for_flush = t_day
            if float(row.spot_price or 0.0) > 0:
                last_bucket_spot = float(row.spot_price)

        if last_bucket_ts is not None:
            _flush_bucket(last_bucket_ts, last_day_for_flush, last_bucket_spot)

        # Ensure Spot-only candles without OI have default zero OI counters
        ordered_candles = sorted(candle_by_ts.values(), key=lambda x: x["ts"])[-bars_limit:]
        for c in ordered_candles:
            c.setdefault("total_ce_oi", 0)
            c.setdefault("total_pe_oi", 0)
            c.setdefault("ce_chg_total", 0)
            c.setdefault("pe_chg_total", 0)
            c.setdefault("candle_ce_doi", 0)
            c.setdefault("candle_pe_doi", 0)
            c.setdefault("net_candle_doi", 0)
            c.setdefault("has_oi", False)

        return {
            "interval": ivl,
            "expiry_tier": tier_filter,
            "current_expiry": resolved_current_expiry,
            "candles": ordered_candles,
            "strikes": sorted(all_strikes),
            "ladder_by_ts": ladder_by_ts,
        }

    # ------------------------------------------------------------------
    # Hybrid L1 (RAM) <-> L2 (DuckDB) Read-Through / Write-Through Layer
    # ------------------------------------------------------------------

    def save_oi_timeline_batch(
        self,
        *,
        underlying: str,
        exchange: str,
        expiry: str,
        expiry_tier: str,
        dte: int,
        lotsize: int,
        timeline: Dict[int, Dict[float, Dict[str, Any]]],
        spot_close_by_ts: Optional[Dict[int, float]] = None,
        symbol_map: Optional[Dict[Tuple[float, str], str]] = None,
    ) -> int:
        """
        Vectorized write-through of an expiry's OI timeline (`{b_ts: {strike: {...}}}`)
        into `oi_snapshots` without clobbering existing non-zero OI, LTP, Vol, Spot, or Greeks.
        """
        if not timeline:
            return 0
        u = underlying.strip().upper()
        ex = exchange.strip().upper()
        exp = expiry.strip().upper()
        tier = str(expiry_tier or "WEEKLY").upper()
        dte_i = int(dte or 0)
        lot_i = max(1, int(lotsize or 1))
        spot_map = spot_close_by_ts or {}
        sorted_spot_ts = sorted(spot_map.keys()) if spot_map else []
        sym_lookup = symbol_map or {}

        def _nearest_spot(ts_sec: int) -> float:
            if ts_sec in spot_map:
                return float(spot_map[ts_sec])
            if not sorted_spot_ts:
                return 0.0
            # Fast bisect for latest spot <= ts_sec
            import bisect
            idx = bisect.bisect_right(sorted_spot_ts, ts_sec) - 1
            if idx >= 0:
                return float(spot_map[sorted_spot_ts[idx]])
            return float(spot_map[sorted_spot_ts[0]])

        rows: List[Tuple[Any, ...]] = []
        for b_ts, strikes_dict in timeline.items():
            ts_sec = int(b_ts)
            t_date = _from_epoch_sec(ts_sec).strftime("%Y-%m-%d")
            spot_p = _nearest_spot(ts_sec)
            for strike, vals in strikes_dict.items():
                k = float(strike)
                if k <= 0:
                    continue
                ce_oi = int(float(vals.get("ce_oi") or 0))
                pe_oi = int(float(vals.get("pe_oi") or 0))
                ce_ltp = float(vals.get("ce_ltp") or 0.0)
                pe_ltp = float(vals.get("pe_ltp") or 0.0)
                ce_vol = int(float(vals.get("ce_vol") or 0))
                pe_vol = int(float(vals.get("pe_vol") or 0))
                if ce_oi <= 0 and pe_oi <= 0 and ce_ltp <= 0 and pe_ltp <= 0:
                    continue
                ce_sym = str(vals.get("ce_symbol") or sym_lookup.get((k, "CE"), ""))
                pe_sym = str(vals.get("pe_symbol") or sym_lookup.get((k, "PE"), ""))
                rows.append(
                    (
                        ts_sec,
                        t_date,
                        u,
                        ex,
                        exp,
                        tier,
                        dte_i,
                        k,
                        spot_p,
                        0.0,
                        ce_sym,
                        pe_sym,
                        ce_oi,
                        pe_oi,
                        ce_ltp,
                        pe_ltp,
                        ce_vol,
                        pe_vol,
                        0.0,
                        0.0,
                        0.0,
                        0.0,
                        0.0,
                        0.0,
                        0.0,
                        0.0,
                        0.0,
                        0.0,
                        lot_i,
                    )
                )

        if not rows:
            return 0

        df = pd.DataFrame(
            rows,
            columns=[
                "ts",
                "trading_date",
                "underlying",
                "exchange",
                "expiry",
                "expiry_tier",
                "dte",
                "strike",
                "spot_price",
                "fut_price",
                "ce_symbol",
                "pe_symbol",
                "ce_oi",
                "pe_oi",
                "ce_ltp",
                "pe_ltp",
                "ce_vol",
                "pe_vol",
                "ce_bid",
                "ce_ask",
                "pe_bid",
                "pe_ask",
                "ce_iv",
                "pe_iv",
                "ce_delta",
                "pe_delta",
                "ce_gamma",
                "pe_gamma",
                "lotsize",
            ],
        )

        with self._connect() as conn:
            conn.register("_tmp_oi_batch_df", df)
            conn.execute("""
                INSERT INTO oi_snapshots SELECT * FROM _tmp_oi_batch_df
                ON CONFLICT (ts, underlying, expiry, strike) DO UPDATE SET
                    spot_price = CASE WHEN excluded.spot_price > 0 AND oi_snapshots.spot_price = 0 THEN excluded.spot_price ELSE oi_snapshots.spot_price END,
                    ce_symbol = CASE WHEN excluded.ce_symbol <> '' THEN excluded.ce_symbol ELSE oi_snapshots.ce_symbol END,
                    pe_symbol = CASE WHEN excluded.pe_symbol <> '' THEN excluded.pe_symbol ELSE oi_snapshots.pe_symbol END,
                    ce_oi = CASE WHEN excluded.ce_oi > 0 OR oi_snapshots.ce_oi = 0 THEN excluded.ce_oi ELSE oi_snapshots.ce_oi END,
                    pe_oi = CASE WHEN excluded.pe_oi > 0 OR oi_snapshots.pe_oi = 0 THEN excluded.pe_oi ELSE oi_snapshots.pe_oi END,
                    ce_ltp = CASE WHEN excluded.ce_ltp > 0 THEN excluded.ce_ltp ELSE oi_snapshots.ce_ltp END,
                    pe_ltp = CASE WHEN excluded.pe_ltp > 0 THEN excluded.pe_ltp ELSE oi_snapshots.pe_ltp END,
                    ce_vol = CASE WHEN excluded.ce_vol > 0 THEN excluded.ce_vol ELSE oi_snapshots.ce_vol END,
                    pe_vol = CASE WHEN excluded.pe_vol > 0 THEN excluded.pe_vol ELSE oi_snapshots.pe_vol END,
                    lotsize = CASE WHEN excluded.lotsize > 1 THEN excluded.lotsize ELSE oi_snapshots.lotsize END
            """)
            conn.unregister("_tmp_oi_batch_df")
        return len(rows)

    def upsert_expiry_day_cache(
        self,
        *,
        underlying: str,
        expiry: str,
        interval: str,
        trading_date: str,
        bar_count: int = 0,
        strike_count: int = 0,
        covered_from_ts: int = 0,
        covered_to_ts: int = 0,
        is_complete: bool = False,
        history_bootstrapped: bool = False,
        exhausted_left: bool = False,
    ) -> None:
        """Record per-(underlying, expiry, interval, trading_date) persistence watermark."""
        now_sec = _to_epoch_sec(datetime.now(IST))
        u = underlying.strip().upper()
        exp = expiry.strip().upper()
        ivl = str(interval or "3m").strip()
        td = str(trading_date).strip()
        if not td:
            return
        with self._connect() as conn:
            existing = conn.execute(
                """
                SELECT bar_count, strike_count, covered_from_ts, covered_to_ts, is_complete, history_bootstrapped, exhausted_left
                FROM expiry_day_cache
                WHERE underlying = ? AND expiry = ? AND interval = ? AND trading_date = ?
                """,
                [u, exp, ivl, td],
            ).fetchone()
            if existing:
                old_bars, old_strikes, old_from, old_to, old_done, old_boot, old_exh = existing
                m_bars = max(int(old_bars or 0), int(bar_count or 0))
                m_strikes = max(int(old_strikes or 0), int(strike_count or 0))
                pos_from = [x for x in (int(old_from or 0), int(covered_from_ts or 0)) if x > 0]
                m_from = min(pos_from) if pos_from else 0
                m_to = max(int(old_to or 0), int(covered_to_ts or 0))
                m_done = bool(old_done) or bool(is_complete)
                m_boot = bool(old_boot) or bool(history_bootstrapped)
                m_exh = bool(old_exh) or bool(exhausted_left)
            else:
                m_bars = int(bar_count or 0)
                m_strikes = int(strike_count or 0)
                m_from = int(covered_from_ts or 0)
                m_to = int(covered_to_ts or 0)
                m_done = bool(is_complete)
                m_boot = bool(history_bootstrapped)
                m_exh = bool(exhausted_left)
            conn.execute(
                """
                INSERT OR REPLACE INTO expiry_day_cache (
                    underlying, expiry, interval, trading_date, bar_count, strike_count,
                    covered_from_ts, covered_to_ts, is_complete, history_bootstrapped, exhausted_left, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [u, exp, ivl, td, m_bars, m_strikes, m_from, m_to, m_done, m_boot, m_exh, now_sec],
            )

    def get_expiry_day_cache(
        self,
        underlying: str,
        expiry: str,
        interval: str,
        trading_date: Optional[str] = None,
    ) -> Dict[str, Dict[str, Any]]:
        u = underlying.strip().upper()
        exp = expiry.strip().upper()
        ivl = str(interval or "3m").strip()
        with self._connect() as conn:
            if trading_date:
                rows = conn.execute(
                    """
                    SELECT trading_date, bar_count, strike_count, covered_from_ts, covered_to_ts, is_complete, history_bootstrapped, exhausted_left, updated_at
                    FROM expiry_day_cache
                    WHERE underlying = ? AND expiry = ? AND interval = ? AND trading_date = ?
                    """,
                    [u, exp, ivl, str(trading_date).strip()],
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT trading_date, bar_count, strike_count, covered_from_ts, covered_to_ts, is_complete, history_bootstrapped, exhausted_left, updated_at
                    FROM expiry_day_cache
                    WHERE underlying = ? AND expiry = ? AND interval = ?
                    ORDER BY trading_date ASC
                    """,
                    [u, exp, ivl],
                ).fetchall()
        return {
            str(r[0]): {
                "trading_date": str(r[0]),
                "bar_count": int(r[1] or 0),
                "strike_count": int(r[2] or 0),
                "covered_from_ts": int(r[3] or 0) or None,
                "covered_to_ts": int(r[4] or 0) or None,
                "is_complete": bool(r[5]),
                "history_bootstrapped": bool(r[6]),
                "exhausted_left": bool(r[7]),
                "updated_at": int(r[8] or 0),
            }
            for r in rows
        }

    def get_expiry_cache_summary(
        self, underlying: str, expiry: str, interval: str
    ) -> Dict[str, Any]:
        """Summarize L2 DuckDB coverage strictly scoped to one `(underlying, expiry, interval)`."""
        u = underlying.strip().upper()
        exp = expiry.strip().upper()
        ivl = str(interval or "3m").strip()
        days = self.get_expiry_day_cache(u, exp, ivl)
        db_bars = sum(int(info.get("bar_count") or 0) for info in days.values())
        pos_from = [int(info["covered_from_ts"]) for info in days.values() if info.get("covered_from_ts")]
        pos_to = [int(info["covered_to_ts"]) for info in days.values() if info.get("covered_to_ts")]
        min_ts = min(pos_from) if pos_from else None
        max_ts = max(pos_to) if pos_to else None
        return {
            "cached_days": sorted(days.keys()),
            "complete_days": sorted(d for d, info in days.items() if info["is_complete"]),
            "history_bootstrapped": any(info["history_bootstrapped"] for info in days.values()),
            "db_oi_bars": db_bars,
            "covered_from_ts": min_ts,
            "covered_to_ts": max_ts,
            "exhausted_left": any(info["exhausted_left"] for info in days.values()),
        }

    def load_spot_candles_range(
        self,
        underlying: str,
        interval: str = "3m",
        *,
        start_ts: Optional[int] = None,
        end_ts: Optional[int] = None,
        limit: int = 1500,
    ) -> List[Dict[str, Any]]:
        """Read Spot OHLC rows from DuckDB (falling back to 1m->interval resampling if needed)."""
        u = underlying.strip().upper()
        ivl = str(interval or "3m").strip()
        step = INTERVAL_SECONDS.get(ivl, 180)

        clauses = ["underlying = ?", "interval = ?"]
        params: List[Any] = [u, ivl]
        if start_ts is not None:
            clauses.append("ts >= ?")
            params.append(int(start_ts))
        if end_ts is not None:
            clauses.append("ts <= ?")
            params.append(int(end_ts))
        params.append(int(limit))

        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT ts, trading_date, open, high, low, close, volume
                FROM spot_candles
                WHERE {' AND '.join(clauses)}
                ORDER BY ts DESC
                LIMIT ?
                """,
                params,
            ).fetchall()

            if not rows and ivl != "1m" and step > 60:
                m1_clauses = ["underlying = ?", "interval = '1m'"]
                m1_params: List[Any] = [u]
                if start_ts is not None:
                    m1_clauses.append("ts >= ?")
                    m1_params.append(int(start_ts))
                if end_ts is not None:
                    m1_clauses.append("ts <= ?")
                    m1_params.append(int(end_ts))
                m1_params.append(int(limit) * max(1, step // 60))
                m1_rows = conn.execute(
                    f"""
                    SELECT ts, trading_date, open, high, low, close, volume
                    FROM spot_candles
                    WHERE {' AND '.join(m1_clauses)}
                    ORDER BY ts DESC
                    LIMIT ?
                    """,
                    m1_params,
                ).fetchall()
                buckets: Dict[int, Dict[str, Any]] = {}
                for ts_v, td, o, h, lo, c, v in reversed(m1_rows):
                    b = (int(ts_v) // step) * step
                    if b not in buckets:
                        buckets[b] = {
                            "ts": b,
                            "trading_date": str(td),
                            "open": float(o),
                            "high": float(h),
                            "low": float(lo),
                            "close": float(c),
                            "volume": int(v or 0),
                        }
                    else:
                        cur = buckets[b]
                        cur["high"] = max(cur["high"], float(h))
                        cur["low"] = min(cur["low"], float(lo))
                        cur["close"] = float(c)
                        cur["volume"] += int(v or 0)
                return sorted(buckets.values(), key=lambda x: x["ts"])[-int(limit) :]

        return [
            {
                "ts": int(r[0]),
                "trading_date": str(r[1]),
                "open": float(r[2]),
                "high": float(r[3]),
                "low": float(r[4]),
                "close": float(r[5]),
                "volume": int(r[6] or 0),
            }
            for r in reversed(rows)
        ]

    def load_expiry_oi_timeline(
        self,
        underlying: str,
        expiry: str,
        interval: str = "3m",
        *,
        start_ts: Optional[int] = None,
        end_ts: Optional[int] = None,
        trading_date: Optional[str] = None,
        limit_bars: int = 1500,
    ) -> Tuple[Dict[int, Dict[float, Dict[str, Any]]], Optional[int], Optional[int], int]:
        """
        Fast DuckDB bucketed read-through for ONE `(underlying, expiry, interval)`.
        Uses DuckDB `arg_max ... FILTER (WHERE > 0)` so sparse zero rows never erase good OI.
        Returns `(timeline_dict, min_bucket_ts, max_bucket_ts, bar_count)`.
        """
        u = underlying.strip().upper()
        exp = expiry.strip().upper()
        ivl = str(interval or "3m").strip()
        step = INTERVAL_SECONDS.get(ivl, 180)

        clauses = ["underlying = ?", "expiry = ?"]
        params: List[Any] = [u, exp]
        if trading_date:
            clauses.append("trading_date = ?")
            params.append(str(trading_date).strip())
        if start_ts is not None:
            clauses.append("ts >= ?")
            params.append(int(start_ts))
        if end_ts is not None:
            clauses.append("ts <= ?")
            params.append(int(end_ts))

        sql = f"""
            WITH recent_buckets AS (
                SELECT DISTINCT (ts // ?) * ? AS b_ts
                FROM oi_snapshots
                WHERE {' AND '.join(clauses)}
                ORDER BY b_ts DESC
                LIMIT ?
            )
            SELECT
                rb.b_ts AS b_ts,
                s.strike,
                COALESCE(arg_max(s.ce_oi, s.ts) FILTER (WHERE s.ce_oi > 0), 0) AS ce_oi,
                COALESCE(arg_max(s.pe_oi, s.ts) FILTER (WHERE s.pe_oi > 0), 0) AS pe_oi,
                COALESCE(arg_max(s.ce_ltp, s.ts) FILTER (WHERE s.ce_ltp > 0), 0.0) AS ce_ltp,
                COALESCE(arg_max(s.pe_ltp, s.ts) FILTER (WHERE s.pe_ltp > 0), 0.0) AS pe_ltp,
                COALESCE(arg_max(s.ce_vol, s.ts) FILTER (WHERE s.ce_vol > 0), 0) AS ce_vol,
                COALESCE(arg_max(s.pe_vol, s.ts) FILTER (WHERE s.pe_vol > 0), 0) AS pe_vol
            FROM oi_snapshots s
            INNER JOIN recent_buckets rb ON (s.ts // ?) * ? = rb.b_ts
            WHERE {' AND '.join('s.' + c for c in clauses)}
            GROUP BY rb.b_ts, s.strike
            ORDER BY rb.b_ts ASC, s.strike ASC
        """
        full_params: List[Any] = [step, step] + params + [int(limit_bars), step, step] + params
        with self._connect() as conn:
            rows = conn.execute(sql, full_params).fetchall()

        if not rows:
            return {}, None, None, 0

        timeline: Dict[int, Dict[float, Dict[str, Any]]] = {}
        for r in rows:
            b_ts = int(r[0])
            k = float(r[1])
            timeline.setdefault(b_ts, {})[k] = {
                "ce_oi": int(r[2] or 0),
                "pe_oi": int(r[3] or 0),
                "ce_ltp": float(r[4] or 0.0),
                "pe_ltp": float(r[5] or 0.0),
                "ce_vol": int(r[6] or 0),
                "pe_vol": int(r[7] or 0),
            }
        min_b = min(timeline.keys())
        max_b = max(timeline.keys())
        return timeline, min_b, max_b, len(timeline)

    def load_latest_expiry_frame(
        self, underlying: str, expiry: Optional[str] = None
    ) -> Optional[Dict[str, Any]]:
        """Load ONLY the single latest persisted snapshot frame (fast cold-start hydration)."""
        u = underlying.strip().upper()
        with self._connect() as conn:
            if expiry:
                row = conn.execute(
                    "SELECT MAX(ts) FROM oi_snapshots WHERE underlying = ? AND expiry = ?",
                    [u, expiry.strip().upper()],
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT MAX(ts) FROM oi_snapshots WHERE underlying = ?",
                    [u],
                ).fetchone()
        if not row or row[0] is None:
            return None
        latest_ts = int(row[0])
        frames = self.load_frames_in_range(u, start_ts=latest_ts, end_ts=latest_ts)
        if not frames:
            return None
        frame = frames[-1]
        if expiry:
            exp_u = expiry.strip().upper()
            frame["expiry_slots"] = [s for s in frame["expiry_slots"] if s.expiry.upper() == exp_u]
            frame["chains_by_expiry"] = {
                k: v for k, v in frame["chains_by_expiry"].items() if k.upper() == exp_u
            }
        return frame if frame["chains_by_expiry"] else None
