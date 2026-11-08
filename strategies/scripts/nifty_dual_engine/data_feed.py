# -*- coding: utf-8 -*-
"""
HP Algo - Multi-Stream Data Feed Adapter
Author & Lead Quant: Prince Pandav
Document Reference: Part 2 & Part 9, NIFTY Quantitative Dual-Engine Master Technical Specification

Synchronously ingests and aligns 4 real-time market data streams from HP Algo / Dhan API:
  Stream 1: Spot NIFTY Index (3-Minute Strategic Regime & 1-Minute Retest Sweeps)
  Stream 2: Continuous NIFTY Futures (Price, LTP & Open Interest for 4-Quadrant Matrix)
  Stream 3: Multi-Strike Option Chain (ATM +/- 10 strikes, Greeks, Weekly & Monthly)
  Stream 4: India VIX (Real-time Volatility Index)
"""

import os
import math
import logging
from datetime import datetime, date, timedelta, time as dt_time
from typing import Dict, Any, List, Optional, Tuple
import pandas as pd

try:
    from openalgo import api as OpenAlgoClient
except ImportError:
    OpenAlgoClient = None

try:
    from .config import EngineConfig
    from .models import PriceOISnapshot
except ImportError:
    from config import EngineConfig
    from models import PriceOISnapshot

logger = logging.getLogger("DualEngineDataFeed")
if not logger.handlers:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")

# Suppress low-level HTTP polling spam from httpx/httpcore
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)


class DualEngineDataFeed:
    """
    Multi-Stream Data Feed Adapter connecting HP Algo / Dhan broker
    to the NIFTY Quantitative Dual-Engine.
    """

    def __init__(
        self,
        api_key: Optional[str] = None,
        host: Optional[str] = None,
        ws_url: Optional[str] = None,
        config: Optional[EngineConfig] = None
    ):
        self.config = config or EngineConfig()
        
        # Load environment settings with defaults
        self.api_key = api_key or os.getenv("OPENALGO_API_KEY") or os.getenv("HP_ALGO_API_KEY", "")
        self.host = host or os.getenv("HOST_SERVER") or os.getenv("OPENALGO_HOST", "http://127.0.0.1:5000")
        self.ws_url = ws_url or os.getenv("WEBSOCKET_URL", "ws://127.0.0.1:8765")

        self.client = None
        if OpenAlgoClient and self.api_key:
            try:
                self.client = OpenAlgoClient(api_key=self.api_key, host=self.host, ws_url=self.ws_url)
                logger.info(f"OpenAlgo API client initialized at {self.host}")
            except Exception as e:
                logger.warning(f"Could not connect to live OpenAlgo client: {e}. Running in simulation/fallback mode.")
        else:
            logger.info("Running in offline/simulation mode (No active API key or OpenAlgo package).")

        # Expiry Caching
        self.cached_weekly_expiry: Optional[str] = None
        self.cached_monthly_expiry: Optional[str] = None
        self.last_expiry_lookup_date: Optional[date] = None

        # Option Candle History Caching for Time-Anchored Pricing
        self._option_candles_cache: Dict[str, pd.DataFrame] = {}

        # Previous bar tracking for deltas
        self.prev_fut_price: float = 0.0
        self.prev_fut_oi: float = 0.0

    # --------------------------------------------------------------------------
    # 1. Active Expiry Discovery
    # --------------------------------------------------------------------------
    def get_active_expiries(self, underlying: str = "NIFTY") -> Tuple[Optional[str], Optional[str]]:
        """
        Discovers the active nearest weekly and monthly option expiry dates.
        Returns: (weekly_expiry_str, monthly_expiry_str) e.g., ("05NOV26", "26NOV26")
        """
        today = datetime.now().date()
        if self.cached_weekly_expiry and self.last_expiry_lookup_date == today:
            return self.cached_weekly_expiry, self.cached_monthly_expiry

        if self.client:
            try:
                res = self.client.expiry(symbol=underlying, exchange="NFO", instrumenttype="options")
                if isinstance(res, dict) and res.get("status") == "success":
                    expiries = res.get("data", [])
                    if expiries:
                        # Normalize expiries to clean DDMMMYY format (e.g. "09NOV26")
                        clean_expiries = [str(e).replace("-", "").upper() for e in expiries]
                        self.cached_weekly_expiry = clean_expiries[0]
                        # Monthly is typically the last expiry of the current month
                        curr_month = clean_expiries[0][2:5]
                        month_expiries = [e for e in clean_expiries if e[2:5] == curr_month]
                        self.cached_monthly_expiry = month_expiries[-1] if month_expiries else clean_expiries[-1]
                        self.last_expiry_lookup_date = today
                        logger.info(f"Discovered Expiries: Weekly={self.cached_weekly_expiry}, Monthly={self.cached_monthly_expiry}")
                        return self.cached_weekly_expiry, self.cached_monthly_expiry
            except Exception as e:
                logger.warning(f"Error fetching expiries from API: {e}")

        # Fallback heuristic calculation for offline / simulation
        # In Indian markets, NIFTY options expire every Thursday (or Tuesday/Wednesday depending on circulars)
        # Find next Thursday
        days_ahead = (3 - today.weekday()) % 7  # 3 = Thursday
        if days_ahead == 0 and datetime.now().time() > dt_time(15, 30):
            days_ahead = 7
        next_thursday = today + timedelta(days=days_ahead)
        fallback_weekly = next_thursday.strftime("%d%b%y").upper()
        self.cached_weekly_expiry = fallback_weekly
        self.cached_monthly_expiry = fallback_weekly
        self.last_expiry_lookup_date = today
        return self.cached_weekly_expiry, self.cached_monthly_expiry

    # --------------------------------------------------------------------------
    # 2. Stream 1: Spot NIFTY Index Candles (3m & 1m)
    # --------------------------------------------------------------------------
    def get_spot_candles(
        self,
        interval: str = "3m",
        days_back: int = 5
    ) -> pd.DataFrame:
        """
        Fetches Spot NIFTY OHLCV historical candle data.
        Interval: '3m' for macro regime & anchor discovery; '1m' for retest sweeps.
        Handles broker timeframe adaptation (e.g. Dhan only supports 1m, so 3m is resampled).
        """
        if self.client:
            try:
                # Dhan and several brokers only support 1m, 5m natively. Use 1m and resample for 3m.
                req_interval = "1m" if interval == "3m" else interval
                end_date = datetime.now().strftime("%Y-%m-%d")
                start_date = (datetime.now() - timedelta(days=days_back)).strftime("%Y-%m-%d")
                df = self.client.history(
                    symbol=self.config.symbol,
                    exchange="NSE_INDEX",
                    interval=req_interval,
                    start_date=start_date,
                    end_date=end_date
                )
                if isinstance(df, pd.DataFrame) and not df.empty:
                    df.columns = [str(c).lower() for c in df.columns]
                    # OpenAlgo SDK sets 'timestamp' as DataFrame index. Ensure 'timestamp' is a regular column.
                    if "timestamp" not in df.columns:
                        df = df.reset_index()
                        if "index" in df.columns and "timestamp" not in df.columns:
                            df.rename(columns={"index": "timestamp"}, inplace=True)

                    if interval == "3m" and req_interval == "1m":
                        # Resample 1m bars to 3m bars
                        ts_col = df["timestamp"]
                        if pd.api.types.is_numeric_dtype(ts_col):
                            df["dt"] = pd.to_datetime(ts_col, unit="s", errors="coerce")
                        else:
                            df["dt"] = pd.to_datetime(ts_col, errors="coerce")
                        df = df.set_index("dt")
                        df_3m = df.resample("3min").agg({
                            "open": "first",
                            "high": "max",
                            "low": "min",
                            "close": "last",
                            "volume": "sum"
                        }).dropna().reset_index()
                        df_3m.rename(columns={"dt": "timestamp"}, inplace=True)
                        return df_3m
                    return df
            except Exception as e:
                logger.warning(f"Error fetching {interval} spot candles from API: {e}")

        # Fallback empty dataframe with standard columns
        return pd.DataFrame(columns=["timestamp", "open", "high", "low", "close", "volume"])

    def get_spot_quote(self) -> Dict[str, Any]:
        """Fetches the real-time LTP and day metrics for Spot NIFTY."""
        if self.client:
            try:
                res = self.client.quotes(symbol=self.config.symbol, exchange="NSE_INDEX")
                if isinstance(res, dict) and res.get("status") == "success":
                    data = res.get("data", res)
                    return {
                        "ltp": float(data.get("ltp", 0.0)),
                        "open": float(data.get("open", 0.0)),
                        "high": float(data.get("high", 0.0)),
                        "low": float(data.get("low", 0.0)),
                        "close": float(data.get("close", 0.0)),
                        "volume": float(data.get("volume", 0.0)),
                        "timestamp": datetime.now()
                    }
                elif isinstance(res, pd.DataFrame) and not res.empty:
                    row = res.iloc[0]
                    return {
                        "ltp": float(row.get("ltp", 0.0)),
                        "open": float(row.get("open", 0.0)),
                        "high": float(row.get("high", 0.0)),
                        "low": float(row.get("low", 0.0)),
                        "close": float(row.get("close", 0.0)),
                        "volume": float(row.get("volume", 0.0)),
                        "timestamp": datetime.now()
                    }
            except Exception as e:
                logger.warning(f"Error fetching spot quote from API: {e}")

        return {"ltp": 24500.0, "open": 24480.0, "high": 24520.0, "low": 24470.0, "close": 24500.0, "volume": 0.0, "timestamp": datetime.now()}

    # --------------------------------------------------------------------------
    # 3. Stream 2: Continuous Futures Price & Open Interest (OI)
    # --------------------------------------------------------------------------
    def get_futures_quote(self) -> Dict[str, Any]:
        """
        Fetches real-time price and Open Interest for continuous NIFTY Futures.
        """
        if self.client:
            try:
                # Query near-month futures symbol (e.g., NIFTY23NOV26FUT)
                _, monthly_exp = self.get_active_expiries()
                fut_symbol = None
                if monthly_exp:
                    clean_m = str(monthly_exp).replace("-", "").upper()
                    fut_symbol = f"{self.config.symbol}{clean_m}FUT"

                if not fut_symbol:
                    try:
                        from services.option_symbol_service import find_near_month_futures
                        fut_meta = find_near_month_futures(self.config.symbol, "NFO")
                        if fut_meta:
                            fut_symbol = fut_meta.get("symbol")
                    except Exception:
                        pass

                if not fut_symbol:
                    fut_symbol = f"{self.config.symbol}-FUT"

                res = self.client.quotes(symbol=fut_symbol, exchange="NFO")
                if isinstance(res, dict) and res.get("status") == "success":
                    data = res.get("data", res)
                    ltp = float(data.get("ltp", 0.0))
                    oi = float(data.get("oi", 0.0))
                    delta_p = ltp - self.prev_fut_price if self.prev_fut_price > 0 else 0.0
                    delta_oi = oi - self.prev_fut_oi if self.prev_fut_oi > 0 else 0.0
                    self.prev_fut_price = ltp
                    self.prev_fut_oi = oi
                    return {
                        "ltp": ltp,
                        "oi": oi,
                        "delta_p": delta_p,
                        "delta_oi": delta_oi,
                        "volume": float(data.get("volume", 0.0)),
                        "bid": float(data.get("bid", 0.0)),
                        "ask": float(data.get("ask", 0.0)),
                        "bid_qty": float(data.get("bid_qty", data.get("total_buy_qty", 0.0))),
                        "ask_qty": float(data.get("ask_qty", data.get("total_sell_qty", 0.0))),
                        "depth": data.get("depth", {}),
                        "timestamp": datetime.now()
                    }
            except Exception as e:
                logger.warning(f"Error fetching futures quote: {e}")

        # Fallback simulation values
        return {
            "ltp": 24545.0,
            "oi": 15000000.0,
            "delta_p": 12.0,
            "delta_oi": 25000.0,
            "volume": 5000.0,
            "bid": 24544.5,
            "ask": 24545.5,
            "bid_qty": 3500.0,
            "ask_qty": 2800.0,
            "depth": {},
            "timestamp": datetime.now()
        }

    # --------------------------------------------------------------------------
    # 4. Stream 3: Multi-Strike Option Chain with Greeks
    # --------------------------------------------------------------------------
    def get_option_chain(
        self,
        expiry: Optional[str] = None,
        strike_count: int = 10,
        with_greeks: bool = True
    ) -> Tuple[float, List[Dict[str, Any]]]:
        """
        Fetches option chain for NIFTY across ATM +/- strike_count strikes with Greeks.
        Returns: (underlying_ltp, chain_list)
        """
        if expiry is None:
            expiry, _ = self.get_active_expiries()

        if expiry:
            expiry = str(expiry).replace("-", "").upper()

        if self.client and expiry:
            try:
                res = self.client.optionchain(
                    underlying=self.config.symbol,
                    exchange="NSE_INDEX",
                    expiry_date=expiry,
                    strike_count=strike_count,
                    with_greeks=with_greeks
                )
                if isinstance(res, dict) and res.get("status") == "success":
                    underlying_ltp = float(res.get("underlying_ltp", 0.0))
                    chain = res.get("chain", [])
                    return underlying_ltp, chain
            except Exception as e:
                logger.warning(f"Error fetching option chain from API: {e}")

        # Offline / Mock Fallback Option Chain for testing
        spot = 24500.0
        mock_chain = []
        for i in range(-strike_count, strike_count + 1):
            k = spot + (i * self.config.strike_step)
            mock_chain.append({
                "strike": k,
                "ce": {
                    "symbol": f"NIFTY{expiry}{int(k)}CE",
                    "ltp": max(10.0, 150.0 - (i * 20.0)),
                    "oi": 200000 + abs(i) * 15000,
                    "volume": 50000,
                    "high": max(15.0, 160.0 - (i * 20.0)),
                    "low": max(5.0, 140.0 - (i * 20.0)),
                    "delta": max(0.05, min(0.95, 0.50 - (i * 0.04))),
                    "theta": -12.5,
                    "iv": 14.2
                },
                "pe": {
                    "symbol": f"NIFTY{expiry}{int(k)}PE",
                    "ltp": max(10.0, 150.0 + (i * 20.0)),
                    "oi": 250000 + (10 - abs(i)) * 20000,
                    "volume": 60000,
                    "high": max(15.0, 160.0 + (i * 20.0)),
                    "low": max(5.0, 140.0 + (i * 20.0)),
                    "delta": max(-0.95, min(-0.05, -0.50 - (i * 0.04))),
                    "theta": -11.8,
                    "iv": 14.5
                }
            })
        return spot, mock_chain

    def get_option_candles(
        self,
        symbol: str,
        interval: str = "1m",
        days_back: int = 1
    ) -> pd.DataFrame:
        """
        Fetches historical candles for an option contract from broker API.
        Caches DataFrame in memory to minimize redundant network queries.
        """
        if symbol in self._option_candles_cache:
            df = self._option_candles_cache[symbol]
            if not df.empty:
                return df

        if self.client:
            try:
                today_str = datetime.now().strftime("%Y-%m-%d")
                start_date = (datetime.now() - timedelta(days=days_back)).strftime("%Y-%m-%d")
                df = self.client.history(
                    symbol=symbol,
                    exchange="NFO",
                    interval=interval,
                    start_date=start_date,
                    end_date=today_str
                )
                if isinstance(df, pd.DataFrame) and not df.empty:
                    df.columns = [str(c).lower() for c in df.columns]
                    if "timestamp" not in df.columns:
                        df = df.reset_index()
                        if "index" in df.columns and "timestamp" not in df.columns:
                            df.rename(columns={"index": "timestamp"}, inplace=True)

                    if "timestamp" in df.columns:
                        if pd.api.types.is_numeric_dtype(df["timestamp"]):
                            df["dt"] = pd.to_datetime(df["timestamp"], unit="s", errors="coerce")
                        else:
                            df["dt"] = pd.to_datetime(df["timestamp"], errors="coerce")
                        if getattr(df["dt"].dt, "tz", None) is not None:
                            df["dt"] = df["dt"].dt.tz_localize(None)

                    self._option_candles_cache[symbol] = df
                    return df
            except Exception as e:
                logger.debug(f"Could not fetch option history for {symbol}: {e}")

        return pd.DataFrame()

    def get_option_bar_at_time(
        self,
        symbol: str,
        target_time: datetime,
        window_mins: int = 3
    ) -> Optional[Dict[str, float]]:
        """
        Retrieves the exact OHLC bar for an option contract at a specific timestamp.
        Filters for bars spanning [target_time - 1min, target_time + window_mins].
        Returns: {'high': ..., 'low': ..., 'open': ..., 'close': ...} or None.
        """
        df = self.get_option_candles(symbol, interval="1m", days_back=1)
        if df.empty or "dt" not in df.columns:
            return None

        clean_time = target_time
        if getattr(clean_time, "tzinfo", None) is not None:
            clean_time = clean_time.replace(tzinfo=None)

        start_win = clean_time - timedelta(minutes=1)
        end_win = clean_time + timedelta(minutes=window_mins + 1)

        mask = (df["dt"] >= start_win) & (df["dt"] <= end_win)
        df_win = df.loc[mask]

        if not df_win.empty:
            return {
                "high": float(df_win["high"].max()),
                "low": float(df_win["low"].min()),
                "open": float(df_win["open"].iloc[0]),
                "close": float(df_win["close"].iloc[-1])
            }
        return None

    # --------------------------------------------------------------------------
    # 5. Stream 4: India VIX
    # --------------------------------------------------------------------------
    def get_india_vix(self) -> float:
        """Fetches the real-time value of India VIX."""
        if self.client:
            try:
                res = self.client.quotes(symbol="INDIA VIX", exchange="NSE_INDEX")
                if isinstance(res, dict) and res.get("status") == "success":
                    data = res.get("data", res)
                    return float(data.get("ltp", 14.0))
                elif isinstance(res, pd.DataFrame) and not res.empty:
                    return float(res.iloc[0].get("ltp", 14.0))
            except Exception as e:
                logger.warning(f"Error fetching India VIX: {e}")
        return 14.50

    # --------------------------------------------------------------------------
    # 6. Synchronous Market Snapshot Generator
    # --------------------------------------------------------------------------
    def get_synchronous_market_snapshot(
        self,
        cluster_engine=None,
        futures_engine=None
    ) -> PriceOISnapshot:
        """
        Creates a unified, synchronous market snapshot combining Spot, Futures, and Option Chain.
        """
        now = datetime.now()
        spot_q = self.get_spot_quote()
        fut_q = self.get_futures_quote()
        spot_ltp, chain = self.get_option_chain()

        atm_strike = round(spot_ltp / self.config.strike_step) * self.config.strike_step

        # Update futures engine if provided
        fut_regime = "NEUTRAL"
        if futures_engine:
            fut_state = futures_engine.update(now, fut_q["ltp"], fut_q["oi"])
            fut_regime = fut_state.get("regime", "NEUTRAL")

        # Update cluster engine if provided
        cluster_pcr = 1.0
        atm_pcr = 1.0
        if cluster_engine and chain:
            metrics = cluster_engine.calculate_cluster_metrics(spot_ltp, chain)
            cluster_pcr = metrics.get("cluster_pcr", 1.0)
            atm_pcr = metrics.get("atm_pcr", 1.0)

        return PriceOISnapshot(
            timestamp=now,
            spot_price=spot_ltp,
            spot_open=spot_q.get("open", spot_ltp),
            spot_high=spot_q.get("high", spot_ltp),
            spot_low=spot_q.get("low", spot_ltp),
            spot_close=spot_ltp,
            spot_volume=spot_q.get("volume", 0.0),
            fut_price=fut_q["ltp"],
            fut_oi=fut_q["oi"],
            fut_delta_p=fut_q.get("delta_p", 0.0),
            fut_delta_oi=fut_q.get("delta_oi", 0.0),
            fut_regime=fut_regime,
            atm_strike=atm_strike,
            cluster_pcr=cluster_pcr,
            atm_pcr=atm_pcr
        )

