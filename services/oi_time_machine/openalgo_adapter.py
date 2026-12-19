# -*- coding: utf-8 -*-
"""
OpenAlgo SDK & HP Algo Data Adapter for Angel One Multi-Expiry Option Chains.

Handles:
  1. Weekly / Monthly / Quarterly expiry discovery via api.expiry() + api.instruments()
  2. Entire option chain symbol resolution (all traded strikes per expiry)
  3. High-throughput batched quotes via api.multiquotes() (Angel 50-token batching handled cleanly)
  4. Selective rate-limit-aware historical OI + OHLC backfill via api.history()
  5. Vectorized local Black-76 IV & Greeks via opengreeks (zero extra broker calls)
"""

from __future__ import annotations

import math
import re
import time
from datetime import date, datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional, Tuple
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

try:
    from openalgo import api as OpenAlgoClient
except ImportError:
    OpenAlgoClient = None

try:
    from opengreeks import black76 as _black76
except ImportError:
    _black76 = None

from .config import OITimeMachineConfig
from .models import ExpirySlot, ExpiryTier, OptionContractMeta, QuoteTick
from services.oi_units import units_per_oi
from utils.logging import get_logger
from utils.thread_safe_cache import LockedTTLCache

logger = get_logger(__name__)
IST = ZoneInfo("Asia/Kolkata")
_SECONDS_PER_YEAR = 365.0 * 86400.0
OPTION_INSTRUMENT_TYPES: Tuple[str, ...] = ("CE", "PE", "OPTIDX", "OPTSTK")
FUTURES_INSTRUMENT_TYPES: Tuple[str, ...] = ("FUT", "FUTIDX", "FUTSTK")


def parse_expiry_date(exp_str: str) -> Optional[date]:
    """Parse '24-DEC-26', '24DEC26', '24-DEC-2026' -> date."""
    if not exp_str:
        return None
    clean = str(exp_str).strip().upper()
    for fmt in ("%d-%b-%y", "%d%b%y", "%d-%b-%Y", "%d%b%Y"):
        try:
            return datetime.strptime(clean, fmt).date()
        except ValueError:
            continue
    return None


def to_ddmmmyy(exp_date: date) -> str:
    return exp_date.strftime("%d%b%y").upper()


def to_dd_mmm_yy(exp_date: date) -> str:
    return exp_date.strftime("%d-%b-%y").upper()


def classify_weekly_monthly_quarterly(
    option_expiries: Iterable[str],
    futures_expiries: Iterable[str] = (),
    *,
    today: Optional[date] = None,
    quarterly_months: Tuple[int, ...] = (3, 6, 9, 12),
    include_weekly: bool = True,
    include_monthly: bool = True,
    include_quarterly: bool = True,
    include_all_expiries: bool = False,
) -> List[ExpirySlot]:
    """
    Classify live option expiries into Weekly, Monthly, and Quarterly slots.

    Rules:
      - Monthly expiries are either listed in `futures_expiries` or the last
        option expiry within a given (year, month).
      - Quarterly expiries are monthly expiries whose calendar month is in
        `quarterly_months` (Mar, Jun, Sep, Dec).
      - Weekly is the nearest live expiry `>= today`.
      - When the nearest weekly ALSO equals the monthly (expiry week of the month),
        we mark that slot with both roles AND still select the next distinct
        monthly/quarterly horizon when available so the multi-horizon matrix always
        spans near, medium, and far capital positioning.
    """
    ref_day = today or datetime.now(IST).date()

    parsed_opts: List[date] = sorted(
        {d for raw in option_expiries if (d := parse_expiry_date(raw)) is not None and d >= ref_day}
    )
    if not parsed_opts:
        return []

    fut_dates = {
        d for raw in futures_expiries if (d := parse_expiry_date(raw)) is not None and d >= ref_day
    }

    # Last option expiry in each (year, month)
    last_in_month: Dict[Tuple[int, int], date] = {}
    for d in parsed_opts:
        ym = (d.year, d.month)
        if ym not in last_in_month or d > last_in_month[ym]:
            last_in_month[ym] = d

    monthly_dates = sorted(
        {d for d in parsed_opts if d in fut_dates or last_in_month.get((d.year, d.month)) == d}
    )
    quarterly_dates = sorted([d for d in monthly_dates if d.month in set(quarterly_months)])

    selected: Dict[date, Dict[str, Any]] = {}

    def _add(d: date, primary_tier: ExpiryTier, role: str) -> None:
        if d not in selected:
            selected[d] = {"tier": primary_tier, "roles": [role]}
        else:
            if role not in selected[d]["roles"]:
                selected[d]["roles"].append(role)

    # 1. Current Weekly = nearest expiry (plus upcoming weeklies if requested for UI switcher)
    if include_weekly:
        weekly_d = parsed_opts[0]
        _add(weekly_d, ExpiryTier.WEEKLY, ExpiryTier.WEEKLY.value)
        if include_all_expiries:
            for extra_d in parsed_opts[1:6]:
                if extra_d not in monthly_dates:
                    _add(extra_d, ExpiryTier.WEEKLY, "NEXT_WEEKLY")

    # 2. Current / Nearest Monthly (prefer current month's monthly; if same as weekly or include_all_expiries, also pick next distinct monthly)
    if include_monthly and monthly_dates:
        m0 = monthly_dates[0]
        _add(m0, ExpiryTier.MONTHLY, ExpiryTier.MONTHLY.value)
        if len(monthly_dates) > 1 and (include_all_expiries or (include_weekly and m0 == parsed_opts[0])):
            _add(monthly_dates[1], ExpiryTier.MONTHLY, "NEXT_MONTHLY")

    # 3. Nearest Quarterly (prefer a distinct quarterly expiry if the monthly slot already covered the current quarter-end)
    if include_quarterly and quarterly_dates:
        q0 = quarterly_dates[0]
        _add(q0, ExpiryTier.QUARTERLY, ExpiryTier.QUARTERLY.value)
        if q0 in selected and selected[q0]["tier"] != ExpiryTier.QUARTERLY and len(quarterly_dates) > 1:
            _add(quarterly_dates[1], ExpiryTier.QUARTERLY, "NEXT_QUARTERLY")
        # Ensure at least one slot carries primary tier QUARTERLY when quarterly_dates exist
        if all(v["tier"] != ExpiryTier.QUARTERLY for v in selected.values()):
            # Promote the furthest selected quarterly date to primary QUARTERLY if distinct
            q_candidates = [d for d in quarterly_dates if d in selected]
            if q_candidates:
                furthest_q = q_candidates[-1]
                # Only overwrite if it isn't the sole weekly slot
                if selected[furthest_q]["tier"] != ExpiryTier.WEEKLY or len(selected) == 1:
                    selected[furthest_q]["tier"] = ExpiryTier.QUARTERLY

    slots: List[ExpirySlot] = []
    for d in sorted(selected.keys()):
        info = selected[d]
        slots.append(
            ExpirySlot(
                expiry=to_ddmmmyy(d),
                expiry_db=to_dd_mmm_yy(d),
                expiry_date=d,
                tier=info["tier"],
                roles=info["roles"],
                dte=max(0, (d - ref_day).days),
            )
        )
    return slots


def normalize_history_dataframe(raw_df: Any, interval: str) -> pd.DataFrame:
    """
    Normalize OpenAlgo api.history() return value into an IST-aware DataFrame
    with columns: [timestamp, open, high, low, close, volume, oi].
    Returns empty DataFrame on error dicts or empty inputs.
    """
    cols = ["timestamp", "open", "high", "low", "close", "volume", "oi"]
    if not isinstance(raw_df, pd.DataFrame) or raw_df.empty:
        return pd.DataFrame(columns=cols)

    df = raw_df.copy()
    df.columns = [str(c).lower() for c in df.columns]
    if "timestamp" not in df.columns:
        df = df.reset_index()
        if "index" in df.columns and "timestamp" not in df.columns:
            df.rename(columns={"index": "timestamp"}, inplace=True)

    if "timestamp" not in df.columns:
        return pd.DataFrame(columns=cols)

    ts = df["timestamp"]
    if pd.api.types.is_numeric_dtype(ts):
        dt = pd.to_datetime(ts, unit="s", utc=True, errors="coerce").dt.tz_convert(IST)
    else:
        dt = pd.to_datetime(ts, errors="coerce")
        if getattr(dt.dt, "tz", None) is None:
            dt = dt.dt.tz_localize(IST)
        else:
            dt = dt.dt.tz_convert(IST)

    df["timestamp"] = dt
    df = df.dropna(subset=["timestamp"])

    for col in ("open", "high", "low", "close"):
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce").fillna(0.0)
        else:
            df[col] = 0.0
    for col in ("volume", "oi"):
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce").fillna(0).astype(int)
        else:
            df[col] = 0

    df = df.sort_values("timestamp").drop_duplicates(subset=["timestamp"]).reset_index(drop=True)
    return df[cols]


class OpenAlgoAngelAdapter:
    """
    Data adapter bridging OpenAlgo SDK (and optional HP Algo internal services)
    for Angel One entire-chain Multi-Expiry OI & History ingestion.
    """

    def __init__(
        self,
        config: OITimeMachineConfig,
        client: Any = None,
    ) -> None:
        self.config = config
        self.client = client
        if self.client is None and OpenAlgoClient is not None and config.api_key:
            self.client = OpenAlgoClient(
                api_key=config.api_key,
                host=config.host,
                ws_url=config.ws_url,
            )

        self._instruments_cache_date: Optional[date] = None
        self._instruments_df: Optional[pd.DataFrame] = None
        self._history_cache: LockedTTLCache = LockedTTLCache(maxsize=256, ttl=300.0)

    @staticmethod
    def _is_intraday_live_window(end_date: str) -> bool:
        """Bypass history cache for today's live/intraday date windows so fresh bars are never masked."""
        today_str = datetime.now(IST).strftime("%Y-%m-%d")
        end_day = str(end_date or "").strip()[:10]
        return bool(end_day) and end_day >= today_str

    # ------------------------------------------------------------------
    # Master Contract & Expiry Discovery
    # ------------------------------------------------------------------

    def get_instruments_df(self, force_refresh: bool = False) -> pd.DataFrame:
        """Load F&O instruments via api.instruments() (served from OpenAlgo SymToken cache)."""
        today = datetime.now(IST).date()
        if (
            not force_refresh
            and self._instruments_df is not None
            and self._instruments_cache_date == today
        ):
            return self._instruments_df

        if self.client is None:
            return pd.DataFrame()

        df = self.client.instruments(exchange=self.config.exchange)
        if isinstance(df, pd.DataFrame) and not df.empty:
            self._instruments_df = df.copy()
            self._instruments_cache_date = today
            return self._instruments_df

        logger.warning(f"api.instruments({self.config.exchange}) returned non-DataFrame: {df}")
        return pd.DataFrame()

    def discover_expiries(self) -> List[ExpirySlot]:
        """Discover and classify Current Weekly + Monthly + Quarterly expiries."""
        opt_exps: List[str] = []
        fut_exps: List[str] = []

        if self.client is not None:
            opt_res = self.client.expiry(
                symbol=self.config.underlying,
                exchange=self.config.exchange,
                instrumenttype="options",
            )
            if isinstance(opt_res, dict) and opt_res.get("status") == "success":
                opt_exps = list(opt_res.get("data", []) or [])

            fut_res = self.client.expiry(
                symbol=self.config.underlying,
                exchange=self.config.exchange,
                instrumenttype="futures",
            )
            if isinstance(fut_res, dict) and fut_res.get("status") == "success":
                fut_exps = list(fut_res.get("data", []) or [])

        # Fallback: extract from instruments dataframe if expiry() returned empty
        if not opt_exps:
            inst_df = self.get_instruments_df()
            if not inst_df.empty:
                sub = self._filter_underlying_instruments(inst_df)
                opt_exps = (
                    sub[sub["instrumenttype"].isin(OPTION_INSTRUMENT_TYPES)]["expiry"]
                    .dropna()
                    .astype(str)
                    .unique()
                    .tolist()
                )
                if not fut_exps:
                    fut_exps = (
                        sub[sub["instrumenttype"].isin(FUTURES_INSTRUMENT_TYPES)]["expiry"]
                        .dropna()
                        .astype(str)
                        .unique()
                        .tolist()
                    )

        slots = classify_weekly_monthly_quarterly(
            opt_exps,
            fut_exps,
            quarterly_months=self.config.quarterly_months,
            include_weekly=self.config.include_weekly,
            include_monthly=self.config.include_monthly,
            include_quarterly=self.config.include_quarterly,
            include_all_expiries=self.config.discover_all_expiries,
        )
        if self.config.current_expiry_only and not self.config.discover_all_expiries and len(slots) > 1:
            slots = [min(slots, key=lambda s: (s.dte, s.expiry_date))]

        # Attach futures contract & lot size metadata from instruments if available
        inst_df = self.get_instruments_df()
        if not inst_df.empty and slots:
            sub = self._filter_underlying_instruments(inst_df)
            fut_rows = sub[sub["instrumenttype"].isin(FUTURES_INSTRUMENT_TYPES)].copy()
            if not fut_rows.empty:
                fut_rows["exp_date"] = fut_rows["expiry"].astype(str).map(parse_expiry_date)
                fut_rows = fut_rows.dropna(subset=["exp_date"]).sort_values("exp_date")

            for slot in slots:
                opt_match = sub[
                    (sub["expiry"].astype(str).str.upper() == slot.expiry_db)
                    & (sub["instrumenttype"].isin(OPTION_INSTRUMENT_TYPES))
                ]
                if not opt_match.empty:
                    lot = pd.to_numeric(opt_match["lotsize"], errors="coerce").dropna()
                    if not lot.empty:
                        slot.lot_size = int(lot.iloc[0])

                if not fut_rows.empty:
                    eligible = fut_rows[fut_rows["exp_date"] >= slot.expiry_date]
                    chosen = eligible.iloc[0] if not eligible.empty else fut_rows.iloc[0]
                    slot.futures_symbol = str(chosen["symbol"])

        return slots

    def _filter_underlying_instruments(self, df: pd.DataFrame) -> pd.DataFrame:
        """Strictly filter SymToken DataFrame to the exact underlying (prevents NIFTY matching NIFTYNXT50)."""
        if df.empty:
            return df
        sym = self.config.underlying
        prefix_re = re.compile(rf"^{re.escape(sym)}\d{{2}}[A-Z]{{3}}\d{{2}}")
        sym_series = df["symbol"].astype(str).str.upper()
        mask = sym_series.str.match(prefix_re)
        if "name" in df.columns:
            name_series = df["name"].astype(str).str.upper().str.strip()
            # Combine exact prefix regex OR exact name match (never substring!)
            mask = mask | (name_series == sym)
        return df[mask].copy()

    def build_chain_universe(
        self,
        expiry_slots: List[ExpirySlot],
        spot_hint: float = 0.0,
    ) -> Dict[str, List[OptionContractMeta]]:
        """
        Return ALL option contracts across every selected ExpirySlot.
        Keyed by slot.expiry (DDMMMYY).
        """
        inst_df = self.get_instruments_df()
        universe: Dict[str, List[OptionContractMeta]] = {s.expiry: [] for s in expiry_slots}
        if inst_df.empty:
            return universe

        sub = self._filter_underlying_instruments(inst_df)
        if sub.empty:
            return universe

        sub["exp_norm"] = sub["expiry"].astype(str).map(
            lambda x: to_ddmmmyy(d) if (d := parse_expiry_date(x)) is not None else ""
        )
        sub["strike_num"] = pd.to_numeric(sub["strike"], errors="coerce").fillna(0.0)

        for slot in expiry_slots:
            rows = sub[
                (sub["exp_norm"] == slot.expiry)
                & (sub["instrumenttype"].isin(OPTION_INSTRUMENT_TYPES))
                & (sub["strike_num"] > 0)
            ].copy()

            if rows.empty:
                continue

            # Optional strike window only if config.strike_count is explicitly set (>0)
            if self.config.strike_count and self.config.strike_count > 0 and spot_hint > 0:
                strikes = sorted(rows["strike_num"].unique().tolist())
                atm_idx = min(range(len(strikes)), key=lambda i: abs(strikes[i] - spot_hint))
                lo = max(0, atm_idx - self.config.strike_count)
                hi = min(len(strikes), atm_idx + self.config.strike_count + 1)
                keep_strikes = set(strikes[lo:hi])
                rows = rows[rows["strike_num"].isin(keep_strikes)]

            rows = rows.sort_values(["strike_num", "instrumenttype"])
            contracts: List[OptionContractMeta] = []
            for r in rows.itertuples(index=False):
                raw_itype = str(r.instrumenttype).upper().strip()
                if raw_itype in ("CE", "PE"):
                    opt_type = raw_itype
                else:
                    sym_up = str(r.symbol).upper().strip()
                    if sym_up.endswith("CE") or sym_up.endswith("CALL"):
                        opt_type = "CE"
                    elif sym_up.endswith("PE") or sym_up.endswith("PUT"):
                        opt_type = "PE"
                    else:
                        continue
                contracts.append(
                    OptionContractMeta(
                        symbol=str(r.symbol),
                        brsymbol=str(getattr(r, "brsymbol", r.symbol)),
                        exchange=str(r.exchange),
                        expiry=slot.expiry,
                        expiry_db=slot.expiry_db,
                        strike=float(r.strike_num),
                        option_type=opt_type,
                        lotsize=int(getattr(r, "lotsize", slot.lot_size) or slot.lot_size or 1),
                        tick_size=float(getattr(r, "tick_size", 0.05) or 0.05),
                        token=str(getattr(r, "token", "")),
                    )
                )
            universe[slot.expiry] = contracts
            if contracts and slot.lot_size <= 1:
                slot.lot_size = contracts[0].lotsize

        return universe

    # ------------------------------------------------------------------
    # Batched Live Market Data (Spot + Futures + Entire Chain)
    # ------------------------------------------------------------------

    def fetch_multiquotes(self, symbol_pairs: List[Dict[str, str]]) -> Dict[Tuple[str, str], QuoteTick]:
        """
        Fetch quotes + OI for all requested symbols via api.multiquotes().
        Handles OpenAlgo's actual {"status": "success", "results": [...]} payload,
        chunks large payloads cleanly so Angel One's 50-token batches stay responsive,
        and isolates per-symbol errors without failing the batch.
        """
        out: Dict[Tuple[str, str], QuoteTick] = {}
        if self.client is None or not symbol_pairs:
            return out

        # Deduplicate while preserving order
        seen = set()
        unique_pairs: List[Dict[str, str]] = []
        for p in symbol_pairs:
            key = (str(p["symbol"]).strip().upper(), str(p["exchange"]).strip().upper())
            if key not in seen and key[0] and key[1]:
                seen.add(key)
                unique_pairs.append({"symbol": key[0], "exchange": key[1]})

        chunk_size = max(50, int(self.config.multiquote_chunk_size))
        for i in range(0, len(unique_pairs), chunk_size):
            chunk = unique_pairs[i : i + chunk_size]
            res = self.client.multiquotes(symbols=chunk)
            if not isinstance(res, dict) or res.get("status") != "success":
                logger.warning(f"multiquotes batch {i // chunk_size + 1} error: {res}")
                continue

            # OpenAlgo server returns "results" (SDK docstring erroneously showed "data")
            rows = res.get("results")
            if rows is None:
                rows = res.get("data", [])

            for row in rows or []:
                if not isinstance(row, dict):
                    continue
                sym = str(row.get("symbol") or "").strip().upper()
                exch = str(row.get("exchange") or "").strip().upper()
                if not sym or not exch:
                    continue
                if "error" in row and "data" not in row:
                    out[(sym, exch)] = QuoteTick(
                        symbol=sym, exchange=exch, error=str(row.get("error"))
                    )
                    continue
                d = row.get("data") if isinstance(row.get("data"), dict) else row
                out[(sym, exch)] = QuoteTick(
                    symbol=sym,
                    exchange=exch,
                    ltp=float(d.get("ltp") or 0.0),
                    open=float(d.get("open") or 0.0),
                    high=float(d.get("high") or 0.0),
                    low=float(d.get("low") or 0.0),
                    prev_close=float(d.get("prev_close") or 0.0),
                    volume=int(float(d.get("volume") or 0)),
                    oi=int(float(d.get("oi") or 0)),
                    bid=float(d.get("bid") or 0.0),
                    ask=float(d.get("ask") or 0.0),
                    bid_qty=int(float(d.get("bid_qty") or 0)),
                    ask_qty=int(float(d.get("ask_qty") or 0)),
                )
        return out

    def fetch_spot_and_entire_chains(
        self,
        expiry_slots: List[ExpirySlot],
        universe: Dict[str, List[OptionContractMeta]],
    ) -> Tuple[float, Dict[str, float], Dict[str, List[Dict[str, Any]]]]:
        """
        Fetch Spot, Futures per expiry, and ALL CE/PE contracts across Weekly+Monthly+Quarterly
        using batched api.multiquotes().

        Returns:
            (spot_price, futures_prices_by_expiry, chains_by_expiry)
        """
        symbol_pairs: List[Dict[str, str]] = [
            {"symbol": self.config.underlying, "exchange": self.config.underlying_exchange}
        ]
        fut_symbols: Dict[str, str] = {}
        for slot in expiry_slots:
            if slot.futures_symbol:
                fut_symbols[slot.expiry] = slot.futures_symbol
                symbol_pairs.append({"symbol": slot.futures_symbol, "exchange": self.config.exchange})

        for slot in expiry_slots:
            for c in universe.get(slot.expiry, []):
                symbol_pairs.append({"symbol": c.symbol, "exchange": c.exchange})

        quotes = self.fetch_multiquotes(symbol_pairs)

        spot_tick = quotes.get((self.config.underlying, self.config.underlying_exchange))
        spot_price = spot_tick.ltp if spot_tick and spot_tick.ltp > 0 else 0.0

        fut_prices: Dict[str, float] = {}
        for exp, fsym in fut_symbols.items():
            ftick = quotes.get((fsym.upper(), self.config.exchange))
            if ftick and ftick.ltp > 0:
                fut_prices[exp] = ftick.ltp

        # Assemble option chain rows per expiry
        now_ist = datetime.now(IST)
        chains_by_expiry: Dict[str, List[Dict[str, Any]]] = {}

        for slot in expiry_slots:
            contracts = universe.get(slot.expiry, [])
            by_strike: Dict[float, Dict[str, Any]] = {}
            for c in contracts:
                q = quotes.get((c.symbol.upper(), c.exchange.upper()))
                row = by_strike.setdefault(c.strike, {"strike": c.strike, "ce": None, "pe": None})
                per_oi_unit = units_per_oi(
                    c.exchange,
                    c.lotsize,
                    underlying=self.config.underlying,
                    expiry=slot.expiry_date,
                    if_unit_unknown=1.0,
                )
                leg_dict = {
                    "symbol": c.symbol,
                    "ltp": q.ltp if q else 0.0,
                    "open": q.open if q else 0.0,
                    "high": q.high if q else 0.0,
                    "low": q.low if q else 0.0,
                    "prev_close": q.prev_close if q else 0.0,
                    "volume": q.volume if q else 0,
                    "oi": q.oi if q else 0,
                    "oi_units_per_count": per_oi_unit,
                    "bid": q.bid if q else 0.0,
                    "ask": q.ask if q else 0.0,
                    "bid_qty": q.bid_qty if q else 0,
                    "ask_qty": q.ask_qty if q else 0,
                    "lotsize": c.lotsize,
                    "tick_size": c.tick_size,
                    "error": q.error if q is not None else "missing_quote",
                }
                row["ce" if c.option_type == "CE" else "pe"] = leg_dict

            chain_rows = [by_strike[k] for k in sorted(by_strike.keys())]
            # Estimate forward price via put-call parity at ATM, else futures/spot
            forward = self._estimate_forward(chain_rows, spot_price, fut_prices.get(slot.expiry, 0.0))
            slot.forward_price = forward

            if self.config.compute_greeks and chain_rows and forward > 0:
                self.attach_local_black76_greeks(chain_rows, slot, forward, now_ist)

            chains_by_expiry[slot.expiry] = chain_rows

        return spot_price, fut_prices, chains_by_expiry

    @staticmethod
    def _estimate_forward(
        chain_rows: List[Dict[str, Any]], spot_price: float, fut_price: float
    ) -> float:
        """Compute synthetic forward F = K + CE - PE around ATM when liquid; fallback to futures/spot."""
        ref = fut_price if fut_price > 0 else spot_price
        if not chain_rows or ref <= 0:
            return ref

        # Pick nearest liquid strike where both CE & PE have quotes
        candidates = []
        for row in chain_rows:
            ce = row.get("ce") or {}
            pe = row.get("pe") or {}
            ce_ltp = float(ce.get("ltp") or 0.0)
            pe_ltp = float(pe.get("ltp") or 0.0)
            if ce_ltp > 0 and pe_ltp > 0:
                candidates.append((abs(row["strike"] - ref), row["strike"] + ce_ltp - pe_ltp))
        if not candidates:
            return ref
        candidates.sort(key=lambda x: x[0])
        syn = candidates[0][1]
        # Guard against stale far-OTM quote glitches (> 3% away from ref)
        if abs(syn - ref) / ref > 0.03:
            return ref
        return round(syn, 4)

    def attach_local_black76_greeks(
        self,
        chain_rows: List[Dict[str, Any]],
        slot: ExpirySlot,
        forward_price: float,
        now_ist: Optional[datetime] = None,
    ) -> None:
        """Vectorized local Black-76 IV + Greeks using opengreeks (0 broker calls)."""
        if _black76 is None or not chain_rows or forward_price <= 0:
            return

        now_dt = now_ist or datetime.now(IST)
        exp_dt = datetime(
            slot.expiry_date.year,
            slot.expiry_date.month,
            slot.expiry_date.day,
            15,
            30,
            tzinfo=IST,
        )
        t_years = max((exp_dt - now_dt).total_seconds() / _SECONDS_PER_YEAR, 1.0 / (365.0 * 24.0))
        r = float(self.config.risk_free_rate_pct) / 100.0

        for opt_key, flag in (("ce", "c"), ("pe", "p")):
            valid_idx: List[int] = []
            prices: List[float] = []
            strikes: List[float] = []
            for idx, row in enumerate(chain_rows):
                leg = row.get(opt_key)
                if not leg:
                    continue
                ltp = float(leg.get("ltp") or 0.0)
                if ltp > 0:
                    valid_idx.append(idx)
                    prices.append(ltp)
                    strikes.append(float(row["strike"]))

            if not valid_idx:
                continue

            p_arr = np.asarray(prices, dtype=float)
            k_arr = np.asarray(strikes, dtype=float)
            f_arr = np.full(len(valid_idx), float(forward_price), dtype=float)
            t_arr = np.full(len(valid_idx), float(t_years), dtype=float)
            r_arr = np.full(len(valid_idx), r, dtype=float)

            try:
                ivs = np.asarray(
                    _black76.implied_volatility_array(p_arr, f_arr, k_arr, r_arr, t_arr, flag),
                    dtype=float,
                )
            except (ValueError, TypeError, ArithmeticError, RuntimeError):
                ivs = np.full(len(valid_idx), 0.15, dtype=float)

            # Replace invalid/NaN IVs with median valid IV (fallback 15%) for stable Greeks
            valid_ivs = ivs[np.isfinite(ivs) & (ivs > 0.005) & (ivs < 3.0)]
            fallback_iv = float(np.median(valid_ivs)) if valid_ivs.size > 0 else 0.15
            sigma_arr = np.where(np.isfinite(ivs) & (ivs > 0.005) & (ivs < 3.0), ivs, fallback_iv)

            try:
                deltas = np.asarray(_black76.delta_array(flag, f_arr, k_arr, t_arr, r_arr, sigma_arr), dtype=float)
                gammas = np.asarray(_black76.gamma_array(flag, f_arr, k_arr, t_arr, r_arr, sigma_arr), dtype=float)
                thetas = np.asarray(_black76.theta_array(flag, f_arr, k_arr, t_arr, r_arr, sigma_arr), dtype=float)
                vegas = np.asarray(_black76.vega_array(flag, f_arr, k_arr, t_arr, r_arr, sigma_arr), dtype=float)
            except (ValueError, TypeError, ArithmeticError, RuntimeError):
                continue

            for pos, row_idx in enumerate(valid_idx):
                leg = chain_rows[row_idx][opt_key]
                raw_iv = ivs[pos]
                leg["iv"] = round(float(raw_iv * 100.0), 2) if np.isfinite(raw_iv) and raw_iv > 0 else 0.0
                leg["delta"] = round(float(deltas[pos]), 4) if np.isfinite(deltas[pos]) else 0.0
                leg["gamma"] = round(float(gammas[pos]), 6) if np.isfinite(gammas[pos]) else 0.0
                leg["theta"] = round(float(thetas[pos]), 4) if np.isfinite(thetas[pos]) else 0.0
                leg["vega"] = round(float(vegas[pos]), 4) if np.isfinite(vegas[pos]) else 0.0

    # ------------------------------------------------------------------
    # Historical OHLC + OI Retrieval (for Time Machine Backfill)
    # ------------------------------------------------------------------

    def fetch_history(
        self,
        symbol: str,
        exchange: str,
        interval: str,
        start_date: str,
        end_date: str,
        prefer_db_first: Optional[bool] = None,
    ) -> pd.DataFrame:
        """
        Fetch historical OHLC + OI bars via OpenAlgo SDK.
        When `prefer_db_first=True`, tries OpenAlgo Historify DuckDB (`source='db'`)
        first before falling back to Angel One (`source='api'`).
        """
        if self.client is None:
            return pd.DataFrame(columns=["timestamp", "open", "high", "low", "close", "volume", "oi"])

        use_db_first = self.config.enable_db if prefer_db_first is None else prefer_db_first
        bypass_cache = self._is_intraday_live_window(end_date)
        cache_key = (symbol, exchange, f"{interval}:{start_date}:{end_date}")
        if not bypass_cache:
            cached = self._history_cache.get(cache_key)
            if cached is not None:
                return cached

        if use_db_first and ":" not in str(start_date):
            try:
                res_db = self.client.history(
                    symbol=symbol,
                    exchange=exchange,
                    interval=interval,
                    start_date=start_date,
                    end_date=end_date,
                    source="db",
                )
                norm_db = normalize_history_dataframe(res_db, interval)
                if not norm_db.empty:
                    if not bypass_cache:
                        self._history_cache[cache_key] = norm_db
                    return norm_db
            except Exception:
                pass

        if self.config.history_delay_seconds > 0:
            time.sleep(self.config.history_delay_seconds)

        res_api = self.client.history(
            symbol=symbol,
            exchange=exchange,
            interval=interval,
            start_date=start_date,
            end_date=end_date,
            source="api",
        )
        norm_api = normalize_history_dataframe(res_api, interval)
        if not bypass_cache and not norm_api.empty:
            self._history_cache[cache_key] = norm_api
        return norm_api

    def fetch_oi_history(
        self,
        symbol: str,
        exchange: str,
        interval: str,
        start_date: str,
        end_date: str,
        *,
        background: bool = False,
    ) -> pd.DataFrame:
        """
        Fetch historical OI bars ONLY (`getOIData`) when supported by the client,
        cutting Angel One history calls in half (1 call/contract instead of Candle+OI).
        Falls back cleanly to `fetch_history()` when OI-only endpoint is absent.
        """
        if self.client is None:
            return pd.DataFrame(columns=["timestamp", "open", "high", "low", "close", "volume", "oi"])

        if hasattr(self.client, "oi_history"):
            bypass_cache = self._is_intraday_live_window(end_date)
            cache_key = (symbol, exchange, f"oi:{interval}:{start_date}:{end_date}")
            if not bypass_cache:
                cached = self._history_cache.get(cache_key)
                if cached is not None:
                    return cached
            if self.config.history_delay_seconds > 0:
                time.sleep(self.config.history_delay_seconds)
            raw = self.client.oi_history(
                symbol=symbol,
                exchange=exchange,
                interval=interval,
                start_date=start_date,
                end_date=end_date,
                background=background,
            )
            norm = normalize_history_dataframe(raw, interval)
            if not bypass_cache and not norm.empty:
                self._history_cache[cache_key] = norm
            return norm

        return self.fetch_history(symbol, exchange, interval, start_date, end_date)
