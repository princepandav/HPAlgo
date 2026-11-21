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
import time
import math
import logging
import threading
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

        # High-Speed Spot and Option Depth Caching (Prevents stale fallback contamination)
        self.last_valid_spot: float = 0.0
        self.last_valid_spot_quote: Optional[Dict[str, Any]] = None
        self._last_spot_fetch_time: float = 0.0

        # Futures Quote Caching
        self._last_valid_fut_quote: Optional[Dict[str, Any]] = None
        self._last_fut_fetch_time: float = 0.0

        # Option Depth Cache: clean_sym -> {"quote": quote, "fetched_at": time.time()}
        self.option_depth_cache: Dict[str, Dict[str, Any]] = {}

        # Option Chain Slicing Cache: {"expiry": str, "underlying_ltp": float, "strike_count": int, "chain": list, "with_greeks": bool, "fetched_at": float}
        self.cached_chain_data: Optional[Dict[str, Any]] = None

        # India VIX Cache
        self.cached_vix: float = 14.50
        self._last_vix_fetch_time: float = 0.0

        # Official Previous Day Close and Day Open Session Caches (Ground Truth)
        self.cached_prev_day_close: float = 0.0
        self.cached_prev_day_close_date: Optional[Any] = None
        self.cached_day_open: float = 0.0
        self.cached_day_open_date: Optional[Any] = None

        # Proactive Broker Rate Limiter & Backoff Tracker
        self._last_broker_quote_time: float = 0.0
        self._rate_limit_backoff_until: float = 0.0
        self._limiter_lock = threading.Lock()

    def _trigger_rate_limit_backoff(self, reason: str = ""):
        """Enforces temporary backoff upon catching broker HTTP 429 / 805 rate limit."""
        backoff_sec = getattr(self.config, "broker_rate_limit_backoff_sec", 2.5)
        self._rate_limit_backoff_until = time.time() + backoff_sec
        logger.warning(
            f"[RateLimitBackoff] {reason}. Activating {backoff_sec:.1f}s backoff window. "
            f"Serving cached market data to protect broker quota."
        )

    def _slice_option_chain(
        self,
        chain: List[Dict[str, Any]],
        underlying_ltp: float,
        target_strike_count: int
    ) -> List[Dict[str, Any]]:
        """
        Slices a larger option chain around ATM to target_strike_count in memory.
        Zero latency in-memory extraction (0ms roundtrip, 0 broker calls).
        """
        if not chain or target_strike_count <= 0:
            return chain

        sorted_chain = sorted(chain, key=lambda x: float(x.get("strike", 0.0)))
        strikes = [float(x.get("strike", 0.0)) for x in sorted_chain]
        if not strikes:
            return chain

        step = getattr(self.config, "strike_step", 50.0)
        atm_strike = round(underlying_ltp / step) * step
        closest_idx = min(range(len(strikes)), key=lambda i: abs(strikes[i] - atm_strike))

        start_idx = max(0, closest_idx - target_strike_count)
        end_idx = min(len(sorted_chain), closest_idx + target_strike_count + 1)
        return [dict(x) for x in sorted_chain[start_idx:end_idx]]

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
        """
        Fetches the real-time LTP and day metrics for Spot NIFTY.
        Caches last valid spot to prevent false dummy drops (e.g. 24500 artifact).
        Accurately extracts prev_close and day open.
        Employs TTL caching and quote rate limiting to prevent broker 805 rate limit errors.
        """
        now_t = time.time()
        today = datetime.now().date()
        ttl = getattr(self.config, "spot_quote_cache_ttl_sec", 1.0)

        # 1. Fast Cache Hit: If cached quote is within TTL, return immediately without network overhead
        if self.last_valid_spot_quote and (now_t - self._last_spot_fetch_time) < ttl:
            cached = dict(self.last_valid_spot_quote)
            cached["timestamp"] = datetime.now()
            return cached

        # 2. Broker Rate Limit Backoff Shield: If currently in backoff window, serve cached data
        if now_t < self._rate_limit_backoff_until and self.last_valid_spot_quote:
            cached = dict(self.last_valid_spot_quote)
            cached["timestamp"] = datetime.now()
            return cached

        if self.client:
            with self._limiter_lock:
                min_interval = getattr(self.config, "broker_quote_min_interval_sec", 1.05)
                time_since_quote = now_t - self._last_broker_quote_time
                if time_since_quote < min_interval:
                    if self.last_valid_spot_quote:
                        cached = dict(self.last_valid_spot_quote)
                        cached["timestamp"] = datetime.now()
                        return cached
                    else:
                        time.sleep(min_interval - time_since_quote)
                self._last_broker_quote_time = time.time()

            try:
                res = self.client.quotes(symbol=self.config.symbol, exchange="NSE_INDEX")
                self._last_spot_fetch_time = time.time()

                if isinstance(res, dict):
                    # Check for rate limit failure
                    if res.get("status") == "failed" or "805" in str(res):
                        self._trigger_rate_limit_backoff("Spot quote rate limit hit (805)")
                        if self.last_valid_spot_quote:
                            return dict(self.last_valid_spot_quote)

                    if res.get("status") == "success":
                        data = res.get("data", res)
                        ltp = float(data.get("ltp", 0.0))
                        if ltp > 0.0:
                            open_p = float(data.get("open", ltp))
                            high_p = float(data.get("high", ltp))
                            low_p = float(data.get("low", ltp))
                            ohlc = data.get("ohlc", {}) if isinstance(data.get("ohlc"), dict) else {}
                            raw_prev = (
                                data.get("prev_close")
                                or data.get("previous_close")
                                or ohlc.get("close")
                                or data.get("close")
                                or 0.0
                            )
                            prev_close = float(raw_prev) if raw_prev else 0.0

                            quote = {
                                "ltp": ltp,
                                "open": open_p,
                                "high": high_p,
                                "low": low_p,
                                "close": prev_close if prev_close > 0.0 else ltp,
                                "prev_close": prev_close,
                                "volume": float(data.get("volume", 0.0)),
                                "timestamp": datetime.now()
                            }
                            self.last_valid_spot = ltp
                            self.last_valid_spot_quote = quote

                            if prev_close > 1000.0 and abs(prev_close - ltp) > 0.01:
                                self.cached_prev_day_close = prev_close
                                self.cached_prev_day_close_date = today
                            if open_p > 1000.0 and self.cached_day_open <= 0.0:
                                self.cached_day_open = open_p
                                self.cached_day_open_date = today
                            return quote
                elif isinstance(res, pd.DataFrame) and not res.empty:
                    row = res.iloc[0]
                    ltp = float(row.get("ltp", 0.0))
                    if ltp > 0.0:
                        open_p = float(row.get("open", ltp))
                        high_p = float(row.get("high", ltp))
                        low_p = float(row.get("low", ltp))
                        raw_prev = (
                            row.get("prev_close")
                            or row.get("previous_close")
                            or row.get("close")
                            or 0.0
                        )
                        prev_close = float(raw_prev) if raw_prev else 0.0

                        quote = {
                            "ltp": ltp,
                            "open": open_p,
                            "high": high_p,
                            "low": low_p,
                            "close": prev_close if prev_close > 0.0 else ltp,
                            "prev_close": prev_close,
                            "volume": float(row.get("volume", 0.0)),
                            "timestamp": datetime.now()
                        }
                        self.last_valid_spot = ltp
                        self.last_valid_spot_quote = quote

                        if prev_close > 1000.0 and abs(prev_close - ltp) > 0.01:
                            self.cached_prev_day_close = prev_close
                            self.cached_prev_day_close_date = today
                        if open_p > 1000.0 and self.cached_day_open <= 0.0:
                            self.cached_day_open = open_p
                            self.cached_day_open_date = today
                        return quote
            except Exception as e:
                err_str = str(e)
                if "805" in err_str or "Rate limit" in err_str:
                    self._trigger_rate_limit_backoff(f"Spot quote rate limit exception (805): {e}")
                else:
                    logger.warning(f"Error fetching spot quote from API: {e}")

        # If client is connected but dropped a single packet/tick, return last known valid quote
        if self.last_valid_spot_quote:
            stale_quote = dict(self.last_valid_spot_quote)
            stale_quote["timestamp"] = datetime.now()
            return stale_quote

        # Offline / simulation fallback
        default_spot = self.last_valid_spot if self.last_valid_spot > 0 else 24500.0
        return {
            "ltp": default_spot,
            "open": default_spot - 20.0,
            "high": default_spot + 20.0,
            "low": default_spot - 30.0,
            "close": default_spot,
            "prev_close": default_spot,
            "volume": 0.0,
            "timestamp": datetime.now()
        }

    def get_previous_day_close(self) -> float:
        """
        Returns the official closing price of Spot NIFTY for the previous trading day.
        Ground Truth Hierarchy:
          1. Cached previous day close for today's session.
          2. Live quote 'prev_close' if valid (> 1000 and not equal to ltp artifact).
          3. Daily historical candle close for yesterday.
          4. Fallback estimation.
        """
        today = datetime.now().date()
        if self.cached_prev_day_close > 1000.0 and self.cached_prev_day_close_date == today:
            return self.cached_prev_day_close

        # Step 1: Check live quote
        quote = self.get_spot_quote()
        p_close = float(quote.get("prev_close", 0.0))
        ltp = float(quote.get("ltp", 0.0))
        if p_close > 1000.0 and (abs(p_close - ltp) > 0.01 or datetime.now().time() <= dt_time(9, 16)):
            self.cached_prev_day_close = p_close
            self.cached_prev_day_close_date = today
            return p_close

        # Step 2: Query historical daily candles
        if self.client:
            try:
                df = self.get_spot_candles(interval="D", days_back=7)
                if isinstance(df, pd.DataFrame) and not df.empty and "close" in df.columns:
                    if "timestamp" in df.columns:
                        ts_series = pd.to_datetime(df["timestamp"])
                        past_df = df[ts_series.dt.date < today]
                        if not past_df.empty:
                            hist_close = float(past_df.iloc[-1]["close"])
                            if hist_close > 1000.0:
                                self.cached_prev_day_close = hist_close
                                self.cached_prev_day_close_date = today
                                return hist_close
                    if len(df) >= 2:
                        hist_close = float(df.iloc[-2]["close"])
                        if hist_close > 1000.0:
                            self.cached_prev_day_close = hist_close
                            self.cached_prev_day_close_date = today
                            return hist_close
            except Exception as e:
                logger.warning(f"Could not fetch historical daily candle for previous close: {e}")

        # Step 3: If quote had any non-zero prev_close
        if p_close > 1000.0:
            self.cached_prev_day_close = p_close
            self.cached_prev_day_close_date = today
            return p_close

        # Step 4: Fallback
        default_val = float(quote.get("open", quote.get("ltp", 24500.0)))
        return default_val

    def get_day_open_price(self) -> float:
        """
        Returns today's 09:15 official opening price of Spot NIFTY.
        Ground Truth Hierarchy:
          1. Cached day open for today's session.
          2. Live quote 'open' price if valid.
          3. First 1m candle of today at 09:15.
          4. Current spot LTP.
        """
        today = datetime.now().date()
        if self.cached_day_open > 1000.0 and self.cached_day_open_date == today:
            return self.cached_day_open

        quote = self.get_spot_quote()
        open_p = float(quote.get("open", 0.0))
        ltp = float(quote.get("ltp", 0.0))

        if open_p > 1000.0 and (abs(open_p - ltp) > 0.01 or datetime.now().time() <= dt_time(9, 16)):
            self.cached_day_open = open_p
            self.cached_day_open_date = today
            return open_p

        # Check 1m candles for today's 09:15 open
        if self.client:
            try:
                df_1m = self.get_spot_candles(interval="1m", days_back=1)
                if isinstance(df_1m, pd.DataFrame) and not df_1m.empty and "open" in df_1m.columns:
                    if "timestamp" in df_1m.columns:
                        ts_series = pd.to_datetime(df_1m["timestamp"])
                        today_df = df_1m[ts_series.dt.date == today]
                        if not today_df.empty:
                            bar_open = float(today_df.iloc[0]["open"])
                            if bar_open > 1000.0:
                                self.cached_day_open = bar_open
                                self.cached_day_open_date = today
                                return bar_open
            except Exception as e:
                logger.warning(f"Could not verify 1m open candle for day open: {e}")

        if open_p > 1000.0:
            self.cached_day_open = open_p
            self.cached_day_open_date = today
            return open_p

        return ltp if ltp > 1000.0 else 24500.0

    # --------------------------------------------------------------------------
    # 2b. Stream 1b: Live Option Contract Quote & 5-Level Market Depth (L2)
    # --------------------------------------------------------------------------
    def get_option_depth_quote(self, symbol: str) -> Dict[str, Any]:
        """
        Fetches high-speed real-time quote and 5-level market depth (L2 order book)
        for a specific target option contract on NFO.
        Uses TTL caching and token rate limiting to prevent broker error 805.
        Returns:
          ltp, bid, ask, bid_qty, ask_qty, volume, oi, depth (buy/sell level lists)
        """
        clean_sym = str(symbol).upper().strip()
        now_t = time.time()
        ttl = getattr(self.config, "option_depth_cache_ttl_sec", 1.0)

        # 1. Fast Cache Hit: If cached depth quote for this symbol is within TTL, return immediately
        if clean_sym in self.option_depth_cache:
            entry = self.option_depth_cache[clean_sym]
            cached_quote = entry.get("quote", entry)
            cached_at = entry.get("fetched_at", 0.0)
            if (now_t - cached_at) < ttl:
                c = dict(cached_quote)
                c["timestamp"] = datetime.now()
                return c

        # 2. Rate Limit Backoff Shield: Return cached depth if in backoff window
        if now_t < self._rate_limit_backoff_until and clean_sym in self.option_depth_cache:
            entry = self.option_depth_cache[clean_sym]
            c = dict(entry.get("quote", entry))
            c["timestamp"] = datetime.now()
            return c

        if self.client and clean_sym:
            with self._limiter_lock:
                min_interval = getattr(self.config, "broker_quote_min_interval_sec", 1.05)
                time_since_quote = now_t - self._last_broker_quote_time
                if time_since_quote < min_interval:
                    if clean_sym in self.option_depth_cache:
                        entry = self.option_depth_cache[clean_sym]
                        c = dict(entry.get("quote", entry))
                        c["timestamp"] = datetime.now()
                        return c
                    else:
                        time.sleep(min_interval - time_since_quote)
                self._last_broker_quote_time = time.time()

            try:
                res = self.client.quotes(symbol=clean_sym, exchange="NFO")
                if isinstance(res, dict):
                    if res.get("status") == "failed" or "805" in str(res):
                        self._trigger_rate_limit_backoff(f"Option depth quote rate limit hit (805) for {clean_sym}")
                        if clean_sym in self.option_depth_cache:
                            entry = self.option_depth_cache[clean_sym]
                            return dict(entry.get("quote", entry))

                    if res.get("status") == "success":
                        data = res.get("data", res)
                        ltp = float(data.get("ltp", 0.0))
                        bid = float(data.get("bid", 0.0))
                        ask = float(data.get("ask", 0.0))
                        bid_qty = float(data.get("bid_qty", data.get("total_buy_qty", 0.0)))
                        ask_qty = float(data.get("ask_qty", data.get("total_sell_qty", 0.0)))
                        depth_raw = data.get("depth", {})
                        
                        buy_levels = depth_raw.get("buy", depth_raw.get("bids", []))
                        sell_levels = depth_raw.get("sell", depth_raw.get("asks", []))
                        
                        # Synthesize top level if depth list is empty but top bid/ask present
                        if not buy_levels and bid > 0:
                            buy_levels = [{"price": bid, "quantity": int(bid_qty) if bid_qty > 0 else 500, "orders": 1}]
                        if not sell_levels and ask > 0:
                            sell_levels = [{"price": ask, "quantity": int(ask_qty) if ask_qty > 0 else 500, "orders": 1}]

                        depth = {
                            "buy": buy_levels,
                            "sell": sell_levels
                        }

                        calc_ltp = ltp if ltp > 0 else (bid + ask) / 2.0 if (bid > 0 and ask > 0) else 0.0
                        quote = {
                            "symbol": clean_sym,
                            "ltp": calc_ltp,
                            "bid": bid if bid > 0 else calc_ltp - 0.20,
                            "ask": ask if ask > 0 else calc_ltp + 0.20,
                            "bid_qty": bid_qty,
                            "ask_qty": ask_qty,
                            "volume": float(data.get("volume", 0.0)),
                            "oi": float(data.get("oi", 0.0)),
                            "high": float(data.get("high", calc_ltp)),
                            "low": float(data.get("low", calc_ltp)),
                            "close": float(data.get("close", calc_ltp)),
                            "depth": depth,
                            "timestamp": datetime.now()
                        }
                        if quote["ltp"] > 0:
                            self.option_depth_cache[clean_sym] = {
                                "quote": quote,
                                "fetched_at": time.time()
                            }
                        return quote
            except Exception as e:
                err_str = str(e)
                if "805" in err_str or "Rate limit" in err_str:
                    self._trigger_rate_limit_backoff(f"Option depth quote rate limit exception (805) for {clean_sym}: {e}")
                else:
                    logger.warning(f"Error fetching live option depth for {clean_sym}: {e}")

            # Return cached depth if network glitch or throttled
            if clean_sym in self.option_depth_cache:
                entry = self.option_depth_cache[clean_sym]
                cached = dict(entry.get("quote", entry))
                cached["timestamp"] = datetime.now()
                return cached

        # Simulation / Offline Fallback Depth
        sim_ltp = 100.0
        return {
            "symbol": clean_sym,
            "ltp": sim_ltp,
            "bid": sim_ltp - 0.15,
            "ask": sim_ltp + 0.15,
            "bid_qty": 3500.0,
            "ask_qty": 2800.0,
            "volume": 25000.0,
            "oi": 500000.0,
            "high": sim_ltp + 15.0,
            "low": sim_ltp - 10.0,
            "close": sim_ltp,
            "depth": {
                "buy": [
                    {"price": sim_ltp - 0.15, "quantity": 1200, "orders": 8},
                    {"price": sim_ltp - 0.20, "quantity": 1500, "orders": 12},
                    {"price": sim_ltp - 0.25, "quantity": 800, "orders": 5}
                ],
                "sell": [
                    {"price": sim_ltp + 0.15, "quantity": 1000, "orders": 7},
                    {"price": sim_ltp + 0.20, "quantity": 1100, "orders": 9},
                    {"price": sim_ltp + 0.25, "quantity": 700, "orders": 4}
                ]
            },
            "timestamp": datetime.now()
        }

    # --------------------------------------------------------------------------
    # 3. Stream 2: Continuous Futures Price & Open Interest (OI)
    # --------------------------------------------------------------------------
    def get_futures_quote(self) -> Dict[str, Any]:
        """
        Fetches real-time price and Open Interest for continuous NIFTY Futures.
        Uses TTL caching and token rate limiting to eliminate redundant broker calls.
        """
        now_t = time.time()
        ttl = getattr(self.config, "futures_quote_cache_ttl_sec", 1.0)

        # 1. Fast Cache Hit: If cached futures quote is within TTL, return immediately
        if self._last_valid_fut_quote and (now_t - self._last_fut_fetch_time) < ttl:
            cached = dict(self._last_valid_fut_quote)
            cached["timestamp"] = datetime.now()
            return cached

        # 2. Rate Limit Backoff Shield: Return cached futures quote if in backoff window
        if now_t < self._rate_limit_backoff_until and self._last_valid_fut_quote:
            cached = dict(self._last_valid_fut_quote)
            cached["timestamp"] = datetime.now()
            return cached

        if self.client:
            with self._limiter_lock:
                min_interval = getattr(self.config, "broker_quote_min_interval_sec", 1.05)
                time_since_quote = now_t - self._last_broker_quote_time
                if time_since_quote < min_interval:
                    if self._last_valid_fut_quote:
                        cached = dict(self._last_valid_fut_quote)
                        cached["timestamp"] = datetime.now()
                        return cached
                    else:
                        time.sleep(min_interval - time_since_quote)
                self._last_broker_quote_time = time.time()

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
                self._last_fut_fetch_time = time.time()

                if isinstance(res, dict):
                    if res.get("status") == "failed" or "805" in str(res):
                        self._trigger_rate_limit_backoff("Futures quote rate limit hit (805)")
                        if self._last_valid_fut_quote:
                            return dict(self._last_valid_fut_quote)

                    if res.get("status") == "success":
                        data = res.get("data", res)
                        ltp = float(data.get("ltp", 0.0))
                        open_p = float(data.get("open", ltp))
                        oi = float(data.get("oi", 0.0))
                        delta_p = ltp - self.prev_fut_price if self.prev_fut_price > 0 else 0.0
                        delta_oi = oi - self.prev_fut_oi if self.prev_fut_oi > 0 else 0.0
                        self.prev_fut_price = ltp
                        self.prev_fut_oi = oi
                        fut_dict = {
                            "ltp": ltp,
                            "open": open_p,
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
                        self._last_valid_fut_quote = fut_dict
                        return fut_dict
            except Exception as e:
                err_str = str(e)
                if "805" in err_str or "Rate limit" in err_str:
                    self._trigger_rate_limit_backoff(f"Futures quote rate limit exception (805): {e}")
                else:
                    logger.warning(f"Error fetching futures quote: {e}")

        if self._last_valid_fut_quote:
            cached = dict(self._last_valid_fut_quote)
            cached["timestamp"] = datetime.now()
            return cached
        return {
            "ltp": 24545.0,
            "open": 24545.0,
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
        Employs intelligent in-memory superset slicing and TTL caching:
          - If a chain with strike_count >= requested strike_count was fetched within TTL,
            returns the sliced chain in < 0.1ms without any broker network roundtrip.
          - Strictly prevents duplicate 42/62 quote requests that cause broker error 805.
        Returns: (underlying_ltp, chain_list)
        """
        if expiry is None:
            expiry, _ = self.get_active_expiries()

        if expiry:
            expiry = str(expiry).replace("-", "").upper()

        now_t = time.time()
        ttl = getattr(self.config, "option_chain_cache_ttl_sec", 3.0)

        # 1. Fast Cache Hit / In-Memory Superset Slicing
        if self.cached_chain_data:
            c_exp = self.cached_chain_data.get("expiry")
            c_ltp = self.cached_chain_data.get("underlying_ltp", 0.0)
            c_strikes = self.cached_chain_data.get("strike_count", 0)
            c_chain = self.cached_chain_data.get("chain", [])
            c_time = self.cached_chain_data.get("fetched_at", 0.0)
            c_greeks = self.cached_chain_data.get("with_greeks", False)

            if c_exp == expiry and (now_t - c_time) < ttl:
                # If cached chain satisfies greeks requirement and has equal or greater strikes
                if c_strikes >= strike_count and (not with_greeks or c_greeks):
                    if c_strikes == strike_count:
                        return c_ltp, [dict(x) for x in c_chain]
                    sliced = self._slice_option_chain(c_chain, c_ltp, strike_count)
                    if sliced:
                        return c_ltp, sliced

                # Safety cooldown: If fetched < 5.0s ago, return cached chain (sliced if possible)
                # to strictly prevent back-to-back 805 rate limit breaches
                if (now_t - c_time) < min(5.0, ttl):
                    sliced = self._slice_option_chain(c_chain, c_ltp, strike_count)
                    return c_ltp, sliced if sliced else [dict(x) for x in c_chain]

        # 2. Broker Rate Limit Backoff Shield: Return cached chain if in backoff window
        if now_t < self._rate_limit_backoff_until and self.cached_chain_data:
            c_ltp = self.cached_chain_data.get("underlying_ltp", 0.0)
            c_chain = self.cached_chain_data.get("chain", [])
            sliced = self._slice_option_chain(c_chain, c_ltp, strike_count)
            return c_ltp, sliced if sliced else [dict(x) for x in c_chain]

        if self.client and expiry:
            with self._limiter_lock:
                min_interval = getattr(self.config, "broker_quote_min_interval_sec", 1.05)
                time_since_quote = now_t - self._last_broker_quote_time
                if time_since_quote < min_interval:
                    if self.cached_chain_data:
                        c_ltp = self.cached_chain_data.get("underlying_ltp", 0.0)
                        c_chain = self.cached_chain_data.get("chain", [])
                        sliced = self._slice_option_chain(c_chain, c_ltp, strike_count)
                        return c_ltp, sliced if sliced else [dict(x) for x in c_chain]
                    else:
                        time.sleep(min_interval - time_since_quote)
                self._last_broker_quote_time = time.time()

            try:
                res = self.client.optionchain(
                    underlying=self.config.symbol,
                    exchange="NSE_INDEX",
                    expiry_date=expiry,
                    strike_count=strike_count,
                    with_greeks=with_greeks
                )
                if isinstance(res, dict):
                    if res.get("status") == "failed" or "805" in str(res):
                        self._trigger_rate_limit_backoff("Option chain rate limit hit (805)")
                        if self.cached_chain_data:
                            c_ltp = self.cached_chain_data.get("underlying_ltp", 0.0)
                            c_chain = self.cached_chain_data.get("chain", [])
                            sliced = self._slice_option_chain(c_chain, c_ltp, strike_count)
                            return c_ltp, sliced if sliced else [dict(x) for x in c_chain]

                    if res.get("status") == "success":
                        underlying_ltp = float(res.get("underlying_ltp", 0.0))
                        chain = res.get("chain", [])
                        if underlying_ltp > 0 and chain:
                            self.cached_chain_data = {
                                "expiry": expiry,
                                "underlying_ltp": underlying_ltp,
                                "strike_count": strike_count,
                                "chain": chain,
                                "with_greeks": with_greeks,
                                "fetched_at": time.time()
                            }
                            if underlying_ltp > 1000.0:
                                self.last_valid_spot = underlying_ltp
                        return underlying_ltp, chain
            except Exception as e:
                err_str = str(e)
                if "805" in err_str or "Rate limit" in err_str:
                    self._trigger_rate_limit_backoff(f"Option chain rate limit exception (805): {e}")
                    if self.cached_chain_data:
                        c_ltp = self.cached_chain_data.get("underlying_ltp", 0.0)
                        c_chain = self.cached_chain_data.get("chain", [])
                        sliced = self._slice_option_chain(c_chain, c_ltp, strike_count)
                        return c_ltp, sliced if sliced else [dict(x) for x in c_chain]
                else:
                    logger.warning(f"Error fetching option chain from API: {e}")

        # If we have cached chain data from earlier, return it
        if self.cached_chain_data:
            c_ltp = self.cached_chain_data.get("underlying_ltp", 0.0)
            c_chain = self.cached_chain_data.get("chain", [])
            sliced = self._slice_option_chain(c_chain, c_ltp, strike_count)
            return c_ltp, sliced if sliced else [dict(x) for x in c_chain]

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
        clean_time = target_time
        if getattr(clean_time, "tzinfo", None) is not None:
            clean_time = clean_time.replace(tzinfo=None)

        days_back_needed = max(1, (datetime.now() - clean_time).days + 2)
        df = self.get_option_candles(symbol, interval="1m", days_back=days_back_needed)
        if df.empty or "dt" not in df.columns:
            return None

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
        """Fetches the real-time value of India VIX with TTL caching."""
        now_t = time.time()
        ttl = getattr(self.config, "vix_cache_ttl_sec", 15.0)
        if self.cached_vix > 0 and (now_t - self._last_vix_fetch_time) < ttl:
            return self.cached_vix

        if self.client:
            try:
                res = self.client.quotes(symbol="INDIA VIX", exchange="NSE_INDEX")
                self._last_vix_fetch_time = time.time()
                if isinstance(res, dict) and res.get("status") == "success":
                    data = res.get("data", res)
                    val = float(data.get("ltp", 14.0))
                    if val > 0:
                        self.cached_vix = val
                        return val
                elif isinstance(res, pd.DataFrame) and not res.empty:
                    val = float(res.iloc[0].get("ltp", 14.0))
                    if val > 0:
                        self.cached_vix = val
                        return val
            except Exception as e:
                logger.warning(f"Error fetching India VIX: {e}")
        return self.cached_vix if self.cached_vix > 0 else 14.50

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

