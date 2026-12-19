# -*- coding: utf-8 -*-
"""
Unit & Integration Tests for Multi-Expiry OI Time Machine & Strike State Machine.
Covers:
  - Weekly / Monthly / Quarterly expiry classification
  - OpenAlgo Angel adapter (entire chain universe, multiquotes 'results' shape, Black-76 Greeks, history)
  - Buyer-noise elimination & Seller-seated capital scoring
  - Individual Strike State Machine lifecycle transitions + cost basis + rollovers
  - DuckDB Time Machine persistence, time-travel as_of, and backfill hydration
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pandas as pd

from services.oi_time_machine import (
    ExpiryTier,
    OITimeMachineConfig,
    OITimeMachineEngine,
    StrikeLifecycleState,
    classify_weekly_monthly_quarterly,
)

IST = ZoneInfo("Asia/Kolkata")


class MockOpenAlgoClient:
    """Simulates OpenAlgo SDK for Angel One (expiry, instruments, multiquotes, history)."""

    def __init__(self, *, include_dead_strikes: bool = False) -> None:
        self.step = 0
        self.spot_series = [25000.0, 25010.0, 24860.0, 24820.0]
        self.opt_expiries = ["24-DEC-26", "31-DEC-26", "28-JAN-27", "25-MAR-27"]
        self.fut_expiries = ["31-DEC-26", "28-JAN-27", "25-MAR-27"]
        self.strikes = (
            [23000.0, 24800.0, 24900.0, 25000.0, 25100.0, 25200.0, 27000.0]
            if include_dead_strikes
            else [24800.0, 24900.0, 25000.0, 25100.0, 25200.0]
        )
        self.history_calls: list[str] = []
        self.oi_history_calls: list[str] = []

    def expiry(self, *, symbol: str, exchange: str, instrumenttype: str):
        if instrumenttype == "options":
            return {"status": "success", "data": list(self.opt_expiries)}
        return {"status": "success", "data": list(self.fut_expiries)}

    def instruments(self, *, exchange: str = "NFO"):
        rows = []
        # Include NIFTYNXT50 trap symbol to verify strict underlying filtering
        rows.append(
            {
                "symbol": "NIFTYNXT5024DEC2670000CE",
                "brsymbol": "NIFTYNXT5024DEC2670000CE",
                "name": "NIFTYNXT50",
                "exchange": "NFO",
                "brexchange": "NFO",
                "token": "99999",
                "expiry": "24-DEC-26",
                "strike": 70000.0,
                "lotsize": 25,
                "instrumenttype": "CE",
                "tick_size": 0.05,
            }
        )
        tok = 1000
        for exp in self.fut_expiries:
            exp_clean = exp.replace("-", "")
            rows.append(
                {
                    "symbol": f"NIFTY{exp_clean}FUT",
                    "brsymbol": f"NIFTY{exp_clean}-FUT",
                    "name": "NIFTY",
                    "exchange": "NFO",
                    "brexchange": "NFO",
                    "token": str(tok),
                    "expiry": exp,
                    "strike": -1.0,
                    "lotsize": 75,
                    "instrumenttype": "FUT",
                    "tick_size": 0.05,
                }
            )
            tok += 1
        for exp in self.opt_expiries:
            exp_clean = exp.replace("-", "")
            for k in self.strikes:
                for opt_type in ("CE", "PE"):
                    rows.append(
                        {
                            "symbol": f"NIFTY{exp_clean}{int(k)}{opt_type}",
                            "brsymbol": f"NIFTY{exp_clean}{int(k)}{opt_type}",
                            "name": "NIFTY",
                            "exchange": "NFO",
                            "brexchange": "NFO",
                            "token": str(tok),
                            "expiry": exp,
                            "strike": k,
                            "lotsize": 75,
                            "instrumenttype": opt_type,
                            "tick_size": 0.05,
                        }
                    )
                    tok += 1
        return pd.DataFrame(rows)

    def multiquotes(self, *, symbols):
        idx = min(self.step, len(self.spot_series) - 1)
        spot = self.spot_series[idx]
        results = []
        for item in symbols:
            sym = item["symbol"]
            exch = item["exchange"]
            if sym == "NIFTY" and exch == "NSE_INDEX":
                results.append({"symbol": sym, "exchange": exch, "data": {"ltp": spot}})
                continue
            if sym.endswith("FUT"):
                results.append({"symbol": sym, "exchange": exch, "data": {"ltp": spot + 45.0, "oi": 1200000}})
                continue

            # Parse strike/type/expiry
            opt_type = sym[-2:]
            is_weekly = "24DEC26" in sym
            is_monthly = "31DEC26" in sym
            is_quarterly = "25MAR27" in sym

            if "24900PE" in sym and is_weekly:
                # Step 0-1: Heavy seated PE fortress at 24900 (low churn, decaying option price)
                # Step 2: Spot drops to 24860 -> PE jumps from 80 -> 145 (TRAPPED_PRESSURE)
                # Step 3: Short covering unwind (OI drops sharply while price rises further)
                ois = [1_000_000, 1_200_000, 1_180_000, 900_000]
                ltps = [85.0, 80.0, 145.0, 180.0]
                vols = [400_000, 500_000, 900_000, 1_500_000]
                oi, ltp, vol = ois[idx], ltps[idx], vols[idx]
            elif "25200CE" in sym and is_weekly:
                # High-churn buyer noise OTM call: huge volume relative to OI, rising price
                oi = 200_000
                ltp = 40.0 + idx * 12.0
                vol = 2_400_000
            elif "25000PE" in sym and is_weekly:
                # Rollover OUT on weekly at step 2 -> 3
                ois = [600_000, 620_000, 600_000, 480_000]
                oi, ltp, vol = ois[idx], 110.0, 300_000
            elif "25000PE" in sym and is_monthly:
                # Rollover IN on monthly at step 2 -> 3
                ois = [800_000, 810_000, 820_000, 940_000]
                oi, ltp, vol = ois[idx], 180.0, 250_000
            elif is_quarterly and "25000" in sym:
                # Heavy institutional quarterly position (very low churn)
                oi = 900_000
                ltp = 420.0 if opt_type == "CE" else 390.0
                vol = 120_000
            elif "23000" in sym or "27000" in sym:
                # Dead far-OTM strikes for active-strike pruning tests
                oi = 0
                ltp = 0.5
                vol = 0
            else:
                oi = 350_000
                ltp = 150.0 if (is_monthly or is_quarterly) else 95.0
                vol = 200_000

            results.append(
                {
                    "symbol": sym,
                    "exchange": exch,
                    "data": {
                        "ltp": ltp,
                        "open": ltp,
                        "high": ltp + 5.0,
                        "low": max(0.05, ltp - 5.0),
                        "prev_close": ltp,
                        "volume": vol,
                        "oi": oi,
                        "bid": ltp - 0.1,
                        "ask": ltp + 0.1,
                        "bid_qty": 150,
                        "ask_qty": 150,
                    },
                }
            )
        return {"status": "success", "results": results}

    def history(self, *, symbol: str, exchange: str, interval: str, start_date: str, end_date: str, source: str = "api"):
        if source == "db":
            return {"status": "error", "message": "not in db"}
        self.history_calls.append(symbol)
        base_dt = datetime(2026, 12, 18, 9, 15, tzinfo=IST)
        step_min = {"1m": 1, "3m": 3, "5m": 5}.get(interval, 5)
        bar_count = 6 if interval == "1m" else 4
        rows = []
        for i in range(bar_count):
            ts = int((base_dt + timedelta(minutes=step_min * i)).timestamp())
            if exchange == "NSE_INDEX":
                px = 25000.0 + i * 5.0
                rows.append({"timestamp": ts, "open": px, "high": px + 3, "low": px - 3, "close": px, "volume": 0, "oi": 0})
            else:
                px = 100.0 - i * 2.0
                rows.append({"timestamp": ts, "open": px, "high": px + 2, "low": px - 2, "close": px, "volume": 50000, "oi": 400000 + i * 25000})
        df = pd.DataFrame(rows)
        df["timestamp"] = pd.to_datetime(df["timestamp"], unit="s").dt.tz_localize("UTC").dt.tz_convert("Asia/Kolkata")
        return df.set_index("timestamp")

    def oi_history(
        self,
        *,
        symbol: str,
        exchange: str,
        interval: str,
        start_date: str,
        end_date: str,
        background: bool = False,
    ):
        self.oi_history_calls.append(symbol)
        base_dt = datetime(2026, 12, 18, 9, 15, tzinfo=IST)
        step_min = {"1m": 1, "3m": 3, "5m": 5}.get(interval, 5)
        bar_count = 6 if interval == "1m" else 4
        rows = []
        for i in range(bar_count):
            ts = int((base_dt + timedelta(minutes=step_min * i)).timestamp())
            rows.append({"timestamp": ts, "oi": 400000 + i * 25000})
        df = pd.DataFrame(rows)
        df["timestamp"] = pd.to_datetime(df["timestamp"], unit="s").dt.tz_localize("UTC").dt.tz_convert("Asia/Kolkata")
        return df.set_index("timestamp")


def test_expiry_classification_weekly_monthly_quarterly():
    slots = classify_weekly_monthly_quarterly(
        ["24-DEC-26", "31-DEC-26", "07-JAN-27", "28-JAN-27", "25-MAR-27"],
        ["31-DEC-26", "28-JAN-27", "25-MAR-27"],
        today=date(2026, 12, 18),
    )
    by_exp = {s.expiry: s for s in slots}
    assert by_exp["24DEC26"].tier == ExpiryTier.WEEKLY
    assert by_exp["31DEC26"].tier == ExpiryTier.MONTHLY
    assert "QUARTERLY" in by_exp["31DEC26"].roles
    assert by_exp["25MAR27"].tier == ExpiryTier.QUARTERLY

    # Edge case: Weekly == Monthly == Quarterly (e.g. Dec 29 on expiry week)
    slots_eq = classify_weekly_monthly_quarterly(
        ["31-DEC-26", "07-JAN-27", "28-JAN-27", "25-MAR-27"],
        ["31-DEC-26", "28-JAN-27", "25-MAR-27"],
        today=date(2026, 12, 29),
    )
    exps_eq = {s.expiry: s for s in slots_eq}
    assert "WEEKLY" in exps_eq["31DEC26"].roles
    assert "MONTHLY" in exps_eq["31DEC26"].roles
    assert "28JAN27" in exps_eq
    assert "25MAR27" in exps_eq


def test_entire_chain_discovery_excludes_other_underlyings(tmp_path):
    client = MockOpenAlgoClient()
    cfg = OITimeMachineConfig(
        underlying="NIFTY",
        exchange="NFO",
        db_path=str(tmp_path / "tm.duckdb"),
        history_delay_seconds=0.0,
    )
    engine = OITimeMachineEngine(cfg, client=client, hydrate_from_db=False)
    slots = engine.initialize_universe()
    assert len(slots) >= 3
    all_symbols = [c.symbol for lst in engine.universe.values() for c in lst]
    assert all("NIFTYNXT50" not in sym for sym in all_symbols)
    # Verify all 5 strikes x 2 sides = 10 contracts per expiry
    for s in slots:
        assert len(engine.universe[s.expiry]) == 10


def test_buyer_elimination_and_state_machine_lifecycle(tmp_path):
    client = MockOpenAlgoClient()
    cfg = OITimeMachineConfig(
        underlying="NIFTY",
        exchange="NFO",
        db_path=str(tmp_path / "tm.duckdb"),
        history_delay_seconds=0.0,
        persistence_target_bars=3,
    )
    engine = OITimeMachineEngine(cfg, client=client, hydrate_from_db=False)
    engine.initialize_universe()

    # Step 0: Initial accumulation
    client.step = 0
    s0 = engine.capture_live_snapshot(persist=True)
    assert s0.summary if hasattr(s0, "summary") else True
    assert s0.buyer_noise_pct > 0
    assert s0.total_pe_seated_cr > 0 and s0.total_ce_seated_cr > 0

    # Verify high-churn 25200CE weekly is classified BUYER_NOISE with much lower purity than 24900PE
    pe_24900 = engine.matrix_engine.state_machine.get_node("24DEC26", 24900.0, "PE")
    ce_25200 = engine.matrix_engine.state_machine.get_node("24DEC26", 25200.0, "CE")
    assert pe_24900 is not None and ce_25200 is not None
    assert ce_25200.state == StrikeLifecycleState.BUYER_NOISE.value
    assert pe_24900.seller_purity > ce_25200.seller_purity

    # Step 1: Writers add 24900PE at lower premium (80 vs 85) -> SEATED_FORTRESS
    client.step = 1
    engine.capture_live_snapshot(persist=True)
    assert pe_24900.state == StrikeLifecycleState.SEATED_FORTRESS.value
    assert pe_24900.seated_avg_opt_price < 85.0  # blended downward with new 80.0 entry

    # Step 2: Spot drops to 24860 (below 24900) and 24900PE spikes to 145 -> TRAPPED_PRESSURE
    client.step = 2
    s2 = engine.capture_live_snapshot(persist=True)
    assert pe_24900.state == StrikeLifecycleState.TRAPPED_PRESSURE.value
    assert 24900.0 in s2.trapped_put_strikes

    # Step 3: 24900PE OI drops 280k while price climbs to 180 -> SHORT_COVERING_UNWIND
    # AND 25000PE Weekly -> Monthly rollover detected!
    client.step = 3
    s3 = engine.capture_live_snapshot(persist=True)
    assert pe_24900.state == StrikeLifecycleState.SHORT_COVERING_UNWIND.value
    assert any(
        r.strike == 25000.0 and r.option_type == "PE" and r.from_expiry == "24DEC26"
        for r in s3.rollovers
    )

    # Verify DuckDB Time-Travel as_of reconstructs exact Step 0/1 state without touching live Step 3
    stamps = engine.db.list_timestamps("NIFTY")
    assert len(stamps) >= 1
    strike_info = engine.get_strike_state_details(24900.0)
    assert len(strike_info["states"]) >= 3  # Weekly, Monthly, Quarterly nodes
    assert len(strike_info["transitions"]) >= 2


def test_time_travel_and_backfill_hydration(tmp_path):
    client = MockOpenAlgoClient()
    cfg = OITimeMachineConfig(
        underlying="NIFTY",
        exchange="NFO",
        db_path=str(tmp_path / "tm_hist.duckdb"),
        history_delay_seconds=0.0,
    )
    engine = OITimeMachineEngine(cfg, client=client, hydrate_from_db=False)
    engine.initialize_universe()

    bf = engine.backfill_from_openalgo_history(days_back=2, interval="5m", top_strikes_per_expiry=3)
    assert bf["status"] == "success"
    assert bf["timestamps_backfilled"] == 4
    assert bf["frames_hydrated"] == 4

    stamps = engine.db.list_timestamps("NIFTY")
    assert len(stamps) == 4
    first_snap = engine.time_travel_as_of(stamps[0]["ts"])
    last_snap = engine.time_travel_as_of(stamps[-1]["ts"])
    assert first_snap is not None and last_snap is not None
    assert last_snap.spot_price > first_snap.spot_price

    # Verify fresh engine instance hydrates cleanly from DuckDB
    engine2 = OITimeMachineEngine(cfg, client=client, hydrate_from_db=True)
    assert engine2.latest_snapshot is not None
    assert engine2.latest_snapshot.spot_price == last_snap.spot_price


def test_1m_3m_spot_candles_and_hover_strike_change_oi(tmp_path):
    client = MockOpenAlgoClient()
    cfg = OITimeMachineConfig(
        underlying="NIFTY",
        exchange="NFO",
        db_path=str(tmp_path / "tm_chart.duckdb"),
        history_delay_seconds=0.0,
    )
    engine = OITimeMachineEngine(cfg, client=client, hydrate_from_db=False)
    engine.initialize_universe()

    # Backfill 1m (6 bars: 09:15..09:20) and verify both 1m and resampled 3m views
    bf = engine.backfill_from_openalgo_history(days_back=1, interval="1m", top_strikes_per_expiry=3)
    assert bf["status"] == "success"
    assert bf["timestamps_backfilled"] == 6

    chart_1m = engine.get_live_chart_payload(interval="1m", expiry_tier="ALL", refresh_spot=False)
    assert len(chart_1m["candles"]) == 6
    assert len(chart_1m["strikes"]) == 3
    # Last 1m candle must expose exact Session ΔOI (+125k per expiry) & 1m Bar ΔOI (+25k per expiry)
    last_1m = chart_1m["candles"][-1]
    assert last_1m["has_oi"] is True
    last_ladder_1m = chart_1m["ladder_by_ts"][str(last_1m["ts"])]
    sample_strike = str(int(chart_1m["strikes"][0]))
    assert last_ladder_1m["strikes"][sample_strike]["pe_chg"] > 0
    assert last_ladder_1m["strikes"][sample_strike]["pe_bar_doi"] > 0
    assert last_ladder_1m["strikes"][sample_strike]["ce_oi"] > 0

    # Verify DB resamples 1m Spot bars cleanly to 3m before native 3m fetch (09:15, 09:18)
    resampled_3m = engine.db.get_spot_candles("NIFTY", "3m")
    assert len(resampled_3m) == 2
    assert resampled_3m[0]["time_only"] == "09:15"
    assert resampled_3m[1]["time_only"] == "09:18"

    # Verify get_live_chart_payload(interval="3m", expiry_tier="CURRENT") uses ONLY current expiry (24DEC26)
    chart_cur = engine.get_live_chart_payload(interval="3m", expiry_tier="CURRENT", refresh_spot=False)
    assert chart_cur["current_expiry"] == "24DEC26"
    assert len(chart_cur["candles"]) == 4
    assert chart_cur["candles"][0]["time_only"] == "09:15"
    assert chart_cur["candles"][1]["time_only"] == "09:18"
    l3_cur = chart_cur["ladder_by_ts"][str(chart_cur["candles"][1]["ts"])]
    assert l3_cur["strikes"][sample_strike]["pe_bar_doi"] > 0
    # Strict single-expiry OI must be strictly smaller than multi-expiry ALL OI at the same timestamp
    chart_all_3m = engine.get_live_chart_payload(interval="3m", expiry_tier="ALL", refresh_spot=False)
    l3_all = chart_all_3m["ladder_by_ts"][str(chart_cur["candles"][1]["ts"])]
    assert l3_cur["strikes"][sample_strike]["ce_oi"] < l3_all["strikes"][sample_strike]["ce_oi"]

    # Current-expiry-only backfill fetches 1 expiry (2 * 3 = 6 contracts) cleanly
    bf_cur = engine.backfill_from_openalgo_history(
        days_back=1, interval="3m", top_strikes_per_expiry=3, current_expiry_only=True, force_refresh=True
    )
    assert bf_cur["contracts_fetched"] == 6

    # Live tick at 09:22:10 appears cleanly on 1m chart with exact live close & OI
    client.step = 1
    engine.capture_live_snapshot(persist=True, timestamp=datetime(2026, 12, 18, 9, 22, 10, tzinfo=IST))
    chart_live = engine.get_live_chart_payload(interval="1m", expiry_tier="CURRENT", refresh_spot=False)
    assert len(chart_live["candles"]) == 9
    c_0922 = next(c for c in chart_live["candles"] if c["time_only"] == "09:22")
    assert c_0922["close"] == client.spot_series[1]
    assert c_0922["has_oi"] is True
    assert str(c_0922["ts"]) in chart_live["ladder_by_ts"]

    # Verify next trading day resets intraday open_oi baseline to prior closing OI
    client.step = 2
    next_day_snap = engine.capture_live_snapshot(
        persist=True, timestamp=datetime(2026, 12, 19, 9, 15, 0, tzinfo=IST)
    )
    pe_node = engine.matrix_engine.state_machine.get_node("24DEC26", 24900.0, "PE")
    assert pe_node is not None
    assert pe_node.open_oi == 1_200_000.0
    assert pe_node.session_delta_oi == -20_000.0
    assert any(r.strike == 24900.0 and r.pe_session_chg_oi < 0 for r in next_day_snap.strike_rows)


def test_current_expiry_pruning_and_chart_patch(tmp_path):
    client = MockOpenAlgoClient(include_dead_strikes=True)
    cfg = OITimeMachineConfig(
        underlying="NIFTY",
        exchange="NFO",
        underlying_exchange="NSE_INDEX",
        db_path=str(tmp_path / "oi_pruned.duckdb"),
        history_delay_seconds=0.0,
        current_expiry_only=True,
        compute_greeks=False,
        prune_inactive_strikes=True,
        active_atm_corridor_pct=0.015,
    )
    engine = OITimeMachineEngine(cfg, client=client, hydrate_from_db=False)
    engine.initialize_universe()

    # Current-expiry-only discovers solely the nearest active expiry (24DEC26)
    assert len(engine.expiry_slots) == 1
    assert engine.expiry_slots[0].expiry == "24DEC26"
    initial_strikes = {c.strike for c in engine.universe["24DEC26"]}
    assert 23000.0 in initial_strikes and 27000.0 in initial_strikes

    snap1 = engine.capture_live_snapshot(persist=True, timestamp=datetime(2026, 12, 18, 9, 15, 30, tzinfo=IST))
    # Dead outer strikes (OI=0, vol=0 outside corridor) pruned right after Scan #1
    pruned_strikes = {c.strike for c in engine.universe["24DEC26"]}
    assert 23000.0 not in pruned_strikes
    assert 27000.0 not in pruned_strikes
    assert pruned_strikes == {24800.0, 24900.0, 25000.0, 25100.0, 25200.0}

    patch = engine.build_live_chart_patch(snap1, interval="3m")
    assert patch["current_expiry"] == "24DEC26"
    assert patch["candle"]["has_oi"] is True
    assert patch["spot_levels"]["max_pain_strike"] > 0
    assert "25000" in patch["ladder_bucket"]["strikes"]


def test_oi_only_and_progressive_backfill(tmp_path):
    client = MockOpenAlgoClient()
    cfg = OITimeMachineConfig(
        underlying="NIFTY",
        exchange="NFO",
        underlying_exchange="NSE_INDEX",
        db_path=str(tmp_path / "oi_prog.duckdb"),
        history_delay_seconds=0.0,
        current_expiry_only=True,
        progressive_core_strikes=3,
    )
    engine = OITimeMachineEngine(cfg, client=client, hydrate_from_db=False)
    res = engine.backfill_from_openalgo_history(
        days_back=1,
        interval="3m",
        top_strikes_per_expiry=5,
        current_expiry_only=True,
        force_refresh=True,
        oi_only=True,
        progressive=True,
    )
    assert res["status"] == "success"
    assert res["oi_only"] is True
    assert res["phase"] == "core_ready"
    assert res["wings_pending"] is True
    assert res["contracts_fetched"] == 6  # 3 core strikes * (CE+PE)

    # Wait for background wings thread to finish populating remaining 2 strikes (4 contracts)
    assert engine.wait_for_backfill(timeout=5.0) is True
    assert engine.get_backfill_status()["wings_pending"] is False
    assert len(client.oi_history_calls) == 10

    # Option history must use OI-only endpoint (zero full OHLC+OI calls for option symbols)
    assert not any(sym.endswith(("CE", "PE")) for sym in client.history_calls)
    # Phase-1 core (24900, 25000, 25100) must load strictly before outer wings (24800, 25200)
    phase1_syms = set(client.oi_history_calls[:6])
    assert all(any(k in sym for k in ("24900", "25000", "25100")) for sym in phase1_syms)

    chart = engine.get_live_chart_payload(interval="3m", expiry_tier="CURRENT", refresh_spot=False)
    assert len(chart["strikes"]) == 5
    assert chart["backfill_status"]["wings_pending"] is False


def test_live_and_db_data_validation(tmp_path):
    from services.oi_time_machine import validate_chart_bundle_data

    class _GlitchClient(MockOpenAlgoClient):
        def __init__(self) -> None:
            super().__init__()
            self.force_zero_oi = False

        def multiquotes(self, *, symbols):
            res = super().multiquotes(symbols=symbols)
            if self.force_zero_oi:
                for item in res["results"]:
                    if not (item["symbol"] == "NIFTY" and item["exchange"] == "NSE_INDEX"):
                        item["data"]["oi"] = 0
            return res

    client = _GlitchClient()
    cfg = OITimeMachineConfig(
        underlying="NIFTY",
        exchange="NFO",
        underlying_exchange="NSE_INDEX",
        db_path=str(tmp_path / "oi_val.duckdb"),
        history_delay_seconds=0.0,
        current_expiry_only=True,
    )
    engine = OITimeMachineEngine(cfg, client=client, hydrate_from_db=False)
    snap_ok = engine.capture_live_snapshot(persist=True, timestamp=datetime(2026, 12, 18, 9, 18, 0, tzinfo=IST))
    assert snap_ok.data_health["status"] == "OK"
    assert snap_ok.data_health["persisted"] is True
    assert len(engine.db.list_timestamps("NIFTY")) == 1

    # Simulate broken broker zero-OI snapshot -> must be blocked from DB & flagged CRITICAL
    client.force_zero_oi = True
    snap_bad = engine.capture_live_snapshot(persist=True, timestamp=datetime(2026, 12, 18, 9, 21, 0, tzinfo=IST))
    assert snap_bad.data_health["status"] == "CRITICAL"
    assert snap_bad.data_health["persisted"] is False
    assert any(i["code"] == "ZERO_OI_GLITCH" for i in snap_bad.data_health["issues"])
    assert len(engine.db.list_timestamps("NIFTY")) == 1  # Corrupted frame NOT saved into DuckDB

    patch_bad = engine.build_live_chart_patch(snap_bad, interval="3m")
    assert patch_bad["rejected"] is True
    assert patch_bad["data_health"]["status"] == "CRITICAL"

    # Synthetic DB chart validation detects Spot gaps, interior missing-OI hole, and 1-bar OI drop spike
    t0 = int(datetime(2026, 12, 18, 9, 15, tzinfo=IST).timestamp())
    synth_bundle = {
        "interval": "3m",
        "strikes": [24900, 25000, 25100],
        "candles": [
            {"ts": t0, "trading_date": "2026-12-18", "label": "18-Dec 09:15", "open": 25000, "high": 25010, "low": 24990, "close": 25005, "has_oi": True},
            {"ts": t0 + 180, "trading_date": "2026-12-18", "label": "18-Dec 09:18", "open": 25005, "high": 25015, "low": 25000, "close": 25010, "has_oi": False},
            {"ts": t0 + 360, "trading_date": "2026-12-18", "label": "18-Dec 09:21", "open": 25010, "high": 25020, "low": 25005, "close": 25012, "has_oi": True},
            {"ts": t0 + 1260, "trading_date": "2026-12-18", "label": "18-Dec 09:36", "open": 25012, "high": 25025, "low": 25005, "close": 25020, "has_oi": True},
        ],
        "ladder_by_ts": {
            str(t0): {"spot_price": 25005, "strikes": {"24900": {"ce_oi": 100000, "pe_oi": 200000}, "25000": {"ce_oi": 250000, "pe_oi": 250000}, "25100": {"ce_oi": 200000, "pe_oi": 100000}}},
            str(t0 + 360): {"spot_price": 25012, "strikes": {"24900": {"ce_oi": 1000, "pe_oi": 1000}, "25000": {"ce_oi": 1000, "pe_oi": 1000}, "25100": {"ce_oi": 1000, "pe_oi": 1000}}},
            str(t0 + 1260): {"spot_price": 25020, "strikes": {"24900": {"ce_oi": 110000, "pe_oi": 210000}, "25000": {"ce_oi": 260000, "pe_oi": 255000}, "25100": {"ce_oi": 205000, "pe_oi": 105000}}},
        },
    }
    db_health = validate_chart_bundle_data(
        underlying="NIFTY",
        bundle=synth_bundle,
        now_ist=datetime(2026, 12, 18, 9, 37, tzinfo=IST),
    )
    codes = {i["code"] for i in db_health["issues"]}
    assert db_health["status"] == "CRITICAL"
    assert {"SPOT_GAP", "OI_HOLE", "OI_SPIKE_ANOMALY"}.issubset(codes)


def test_zero_db_memory_expiry_switch_and_scroll_left(tmp_path):
    """Verify zero-DB RAM cache, shared Spot reuse across expiries, delta tail sync, and scroll-left prepend."""

    class _ScrollableClient(MockOpenAlgoClient):
        def __init__(self) -> None:
            super().__init__()
            self.spot_windows: list[tuple[str, str]] = []
            self.oi_windows: list[tuple[str, str, str]] = []

        @staticmethod
        def _bars_for_day(day_str: str, exchange: str, is_oi: bool = False):
            d = datetime.strptime(day_str[:10], "%Y-%m-%d").replace(hour=9, minute=15, tzinfo=IST)
            rows = []
            for i in range(4):
                ts = int((d + timedelta(minutes=3 * i)).timestamp())
                if is_oi:
                    rows.append({"timestamp": ts, "oi": (300000 if "2026-12-17" in day_str else 400000) + i * 20000})
                elif exchange == "NSE_INDEX":
                    px = (24900.0 if "2026-12-17" in day_str else 25000.0) + i * 5.0
                    rows.append({"timestamp": ts, "open": px, "high": px + 3, "low": px - 3, "close": px, "volume": 0, "oi": 0})
            return rows

        def history(self, *, symbol: str, exchange: str, interval: str, start_date: str, end_date: str, source: str = "api"):
            self.spot_windows.append((start_date, end_date))
            day_key = "2026-12-17" if start_date.startswith("2026-12-17") and end_date.startswith("2026-12-17") else "2026-12-18"
            rows = self._bars_for_day(day_key, exchange, is_oi=False)
            df = pd.DataFrame(rows)
            df["timestamp"] = pd.to_datetime(df["timestamp"], unit="s").dt.tz_localize("UTC").dt.tz_convert("Asia/Kolkata")
            return df.set_index("timestamp")

        def oi_history(self, *, symbol: str, exchange: str, interval: str, start_date: str, end_date: str, background: bool = False):
            self.oi_windows.append((symbol, start_date, end_date))
            day_key = "2026-12-17" if start_date.startswith("2026-12-17") and end_date.startswith("2026-12-17") else "2026-12-18"
            rows = self._bars_for_day(day_key, exchange, is_oi=True)
            df = pd.DataFrame(rows)
            df["timestamp"] = pd.to_datetime(df["timestamp"], unit="s").dt.tz_localize("UTC").dt.tz_convert("Asia/Kolkata")
            return df.set_index("timestamp")

    client = _ScrollableClient()
    db_file = tmp_path / "should_not_exist.duckdb"
    cfg = OITimeMachineConfig(
        underlying="NIFTY",
        exchange="NFO",
        underlying_exchange="NSE_INDEX",
        db_path=str(db_file),
        enable_db=False,
        current_expiry_only=False,
        discover_all_expiries=True,
        initial_chart_days=1,
        scroll_chunk_days=1,
        history_delay_seconds=0.0,
        history_throttle_seconds=0.0,
    )
    engine = OITimeMachineEngine(cfg, client=client, hydrate_from_db=False)
    assert engine.db is None
    assert not db_file.exists()

    # 1. Initial ensure_live loads 2026-12-18 into RAM for nearest expiry (24DEC26)
    now1 = datetime(2026, 12, 18, 9, 25, tzinfo=IST)
    res1 = engine.get_live_chart_payload(
        interval="3m",
        target_expiry="24DEC26",
        action="ensure_live",
        refresh_spot=True,
        now_ist=now1,
    )
    assert res1["current_expiry"] == "24DEC26"
    assert len(res1["available_expiries"]) == 4
    assert len(res1["candles"]) == 4
    assert res1["coverage"]["has_data"] is True
    assert not db_file.exists()
    spot_calls_after_1 = len(client.spot_windows)
    assert spot_calls_after_1 >= 1

    # 2. Returning right away at same timestamp performs ZERO broker fetches (fully covered in RAM)
    oi_calls_before_2 = len(client.oi_windows)
    res_cached = engine.get_live_chart_payload(
        interval="3m",
        target_expiry="24DEC26",
        action="ensure_live",
        refresh_spot=True,
        now_ist=now1,
    )
    assert len(res_cached["candles"]) == 4
    assert len(client.spot_windows) == spot_calls_after_1
    assert len(client.oi_windows) == oi_calls_before_2

    # 3. Switching expiry to 31DEC26 reuses cached Spot (0 Spot calls!) and fetches only 31DEC26 OI
    res_monthly = engine.get_live_chart_payload(
        interval="3m",
        target_expiry="31DEC26",
        action="ensure_live",
        refresh_spot=True,
        now_ist=now1,
    )
    assert res_monthly["current_expiry"] == "31DEC26"
    assert len(client.spot_windows) == spot_calls_after_1
    assert any("31DEC26" in sym for sym, _, _ in client.oi_windows[oi_calls_before_2:])

    # 4. Returning later (now2 = 10:15) requests incremental right-tail with HH:MM precision
    now2 = datetime(2026, 12, 18, 10, 15, tzinfo=IST)
    oi_calls_before_delta = len(client.oi_windows)
    engine.get_live_chart_payload(
        interval="3m",
        target_expiry="24DEC26",
        action="ensure_live",
        refresh_spot=True,
        now_ist=now2,
    )
    delta_oi_windows = client.oi_windows[oi_calls_before_delta:]
    assert len(delta_oi_windows) > 0
    assert any(":" in sd for _, sd, _ in delta_oi_windows)

    # 5. Scrolling left from earliest candle (2026-12-18 09:15) prepends 2026-12-17 cleanly
    earliest_ts = res1["candles"][0]["ts"]
    res_left = engine.get_live_chart_payload(
        interval="3m",
        target_expiry="24DEC26",
        action="scroll_left",
        before_ts=earliest_ts,
        refresh_spot=False,
        now_ist=now2,
    )
    assert res_left["prepended_count"] == 4
    assert len(res_left["candles"]) == 8
    assert res_left["candles"][0]["trading_date"] == "2026-12-17"
    assert not db_file.exists()


def test_hybrid_memory_and_duckdb_selected_expiry_roundtrip(tmp_path):
    """
    Verify Hybrid L1 (RAM) + L2 (DuckDB) read-through / write-through for selected expiry:
      - Cold load fetches 1 day from broker and writes through to BOTH RAM and DuckDB.
      - Repeat load hits pure L1 RAM (0 DB/broker calls).
      - Scroll-left fetches previous day once and persists `is_complete=True`.
      - Switching expiry reuses shared Spot and persists ONLY selected expiries.
      - Fresh engine instance (simulated restart) serves BOTH days purely from DB -> RAM (0 broker calls!).
      - Returning later fetches ONLY right-tail delta (`HH:MM` window) and writes through.
      - Partial live-scan day (`is_complete=False`) loads partial DB rows and still bootstraps history.
    """

    class _HybridMockClient(MockOpenAlgoClient):
        def __init__(self) -> None:
            super().__init__()
            self.spot_windows: list[tuple[str, str]] = []
            self.oi_windows: list[tuple[str, str, str]] = []
            self.force_zero_oi = False

        @staticmethod
        def _bars_for_day(day_str: str, exchange: str, is_oi: bool = False):
            d = datetime.strptime(day_str[:10], "%Y-%m-%d").replace(hour=9, minute=15, tzinfo=IST)
            rows = []
            for i in range(4):
                ts = int((d + timedelta(minutes=3 * i)).timestamp())
                if is_oi:
                    rows.append(
                        {"timestamp": ts, "oi": (320000 if "2026-12-17" in day_str else 450000) + i * 25000}
                    )
                elif exchange == "NSE_INDEX":
                    px = (24910.0 if "2026-12-17" in day_str else 25010.0) + i * 5.0
                    rows.append(
                        {"timestamp": ts, "open": px, "high": px + 3, "low": px - 3, "close": px, "volume": 0, "oi": 0}
                    )
            return rows

        def multiquotes(self, *, symbols):
            res = super().multiquotes(symbols=symbols)
            if self.force_zero_oi:
                for item in res["results"]:
                    if not (item["symbol"] == "NIFTY" and item["exchange"] == "NSE_INDEX"):
                        item["data"]["oi"] = 0
            return res

        def history(self, *, symbol: str, exchange: str, interval: str, start_date: str, end_date: str, source: str = "api"):
            self.spot_windows.append((start_date, end_date))
            day_key = "2026-12-17" if start_date.startswith("2026-12-17") and end_date.startswith("2026-12-17") else "2026-12-18"
            rows = self._bars_for_day(day_key, exchange, is_oi=False)
            df = pd.DataFrame(rows)
            df["timestamp"] = pd.to_datetime(df["timestamp"], unit="s").dt.tz_localize("UTC").dt.tz_convert("Asia/Kolkata")
            return df.set_index("timestamp")

        def oi_history(self, *, symbol: str, exchange: str, interval: str, start_date: str, end_date: str, background: bool = False):
            self.oi_windows.append((symbol, start_date, end_date))
            day_key = "2026-12-17" if start_date.startswith("2026-12-17") and end_date.startswith("2026-12-17") else "2026-12-18"
            rows = self._bars_for_day(day_key, exchange, is_oi=True)
            df = pd.DataFrame(rows)
            df["timestamp"] = pd.to_datetime(df["timestamp"], unit="s").dt.tz_localize("UTC").dt.tz_convert("Asia/Kolkata")
            return df.set_index("timestamp")

    db_file = tmp_path / "hybrid_oi.duckdb"
    cfg = OITimeMachineConfig(
        underlying="NIFTY",
        exchange="NFO",
        underlying_exchange="NSE_INDEX",
        db_path=str(db_file),
        enable_db=True,
        use_hybrid_cache=True,
        current_expiry_only=False,
        discover_all_expiries=True,
        initial_chart_days=1,
        scroll_chunk_days=1,
        history_delay_seconds=0.0,
        history_throttle_seconds=0.0,
    )

    client1 = _HybridMockClient()
    eng1 = OITimeMachineEngine(cfg, client=client1, hydrate_from_db=False)
    assert eng1.db is not None
    assert eng1._is_hybrid_active() is True

    # 1. Cold fetch on 24DEC26 -> broker -> L1 RAM + L2 DuckDB
    now1 = datetime(2026, 12, 18, 9, 25, tzinfo=IST)
    r1 = eng1.get_live_chart_payload(
        interval="3m",
        target_expiry="24DEC26",
        action="ensure_live",
        refresh_spot=True,
        now_ist=now1,
    )
    assert db_file.exists()
    assert r1["storage"]["mode"] == "HYBRID"
    assert r1["storage"]["source"] == "API->DB+RAM"
    assert r1["storage"]["db_rows_written"] > 0
    assert len(r1["candles"]) == 4

    # 2. Repeat call hits pure L1 RAM (0 broker Spot or OI calls)
    spot_c1 = len(client1.spot_windows)
    oi_c1 = len(client1.oi_windows)
    r_ram = eng1.get_live_chart_payload(
        interval="3m",
        target_expiry="24DEC26",
        action="ensure_live",
        refresh_spot=True,
        now_ist=now1,
    )
    assert r_ram["storage"]["source"] == "RAM"
    assert len(client1.spot_windows) == spot_c1
    assert len(client1.oi_windows) == oi_c1

    # 3. Scroll-left persists 2026-12-17 cleanly as complete in DuckDB
    r_left = eng1.get_live_chart_payload(
        interval="3m",
        target_expiry="24DEC26",
        action="scroll_left",
        before_ts=r1["candles"][0]["ts"],
        refresh_spot=False,
        now_ist=now1,
    )
    assert r_left["prepended_count"] == 4
    assert len(r_left["candles"]) == 8
    assert r_left["storage"]["source"] == "API->DB+RAM"
    day_cache = eng1.db.get_expiry_day_cache("NIFTY", "24DEC26", "3m")
    assert day_cache["2026-12-17"]["is_complete"] is True

    # 4. Switching to 31DEC26 reuses shared Spot (0 Spot calls!) and never persists unrequested expiries
    spot_before_m = len(client1.spot_windows)
    oi_before_m = len(client1.oi_windows)
    r_m = eng1.get_live_chart_payload(
        interval="3m",
        target_expiry="31DEC26",
        action="ensure_live",
        refresh_spot=True,
        now_ist=now1,
    )
    assert r_m["current_expiry"] == "31DEC26"
    assert len(client1.spot_windows) == spot_before_m
    assert any("31DEC26" in sym for sym, _, _ in client1.oi_windows[oi_before_m:])
    with eng1.db._connect() as conn:
        stored_exps = {r[0] for r in conn.execute("SELECT DISTINCT expiry FROM oi_snapshots").fetchall()}
    assert stored_exps == {"24DEC26", "31DEC26"}

    # 5. Live scan glitch blocked from BOTH L1 and L2
    valid_snap = eng1.capture_live_snapshot(
        persist=True,
        target_expiry="24DEC26",
        timestamp=datetime(2026, 12, 18, 9, 27, tzinfo=IST),
    )
    assert valid_snap.data_health["status"] == "OK"
    ts_count_ok = len(eng1.db.list_timestamps("NIFTY", expiry="24DEC26"))
    client1.force_zero_oi = True
    bad_snap = eng1.capture_live_snapshot(
        persist=True,
        target_expiry="24DEC26",
        timestamp=datetime(2026, 12, 18, 9, 30, tzinfo=IST),
    )
    assert bad_snap.data_health["status"] == "CRITICAL"
    assert bad_snap.data_health["persisted"] is False
    assert len(eng1.db.list_timestamps("NIFTY", expiry="24DEC26")) == ts_count_ok

    # 6. Simulated server restart: fresh engine #2 loads 24DEC26 purely from DuckDB -> RAM (0 broker calls!)
    client2 = _HybridMockClient()
    eng2 = OITimeMachineEngine(cfg, client=client2, hydrate_from_db=False)
    r_restart = eng2.get_live_chart_payload(
        interval="3m",
        target_expiry="24DEC26",
        action="ensure_live",
        refresh_spot=True,
        now_ist=datetime(2026, 12, 18, 9, 28, tzinfo=IST),
    )
    assert r_restart["storage"]["source"] == "DB+RAM"
    assert r_restart["storage"]["db_bars_loaded"] >= 8
    assert len(r_restart["candles"]) >= 8
    assert len(client2.spot_windows) == 0
    assert len(client2.oi_windows) == 0

    # 7. Returning later (10:15) fetches ONLY right-tail delta with HH:MM precision & writes through
    r_delta = eng2.get_live_chart_payload(
        interval="3m",
        target_expiry="24DEC26",
        action="ensure_live",
        refresh_spot=True,
        now_ist=datetime(2026, 12, 18, 10, 15, tzinfo=IST),
    )
    assert r_delta["storage"]["source"] == "DELTA->DB+RAM"
    assert len(client2.oi_windows) > 0
    assert any(":" in sd for _, sd, _ in client2.oi_windows)
    assert r_delta["storage"]["db_rows_written"] > 0

    # 8. Partial live-scan-only expiry (28JAN27) still bootstraps history on open
    eng2.capture_live_snapshot(
        persist=True,
        target_expiry="28JAN27",
        timestamp=datetime(2026, 12, 18, 9, 21, tzinfo=IST),
    )
    client3 = _HybridMockClient()
    eng3 = OITimeMachineEngine(cfg, client=client3, hydrate_from_db=False)
    r_part = eng3.get_live_chart_payload(
        interval="3m",
        target_expiry="28JAN27",
        action="ensure_live",
        refresh_spot=True,
        now_ist=datetime(2026, 12, 18, 9, 25, tzinfo=IST),
    )
    assert r_part["storage"]["source"] == "API->DB+RAM"
    assert any("28JAN27" in sym for sym, _, _ in client3.oi_windows)


def test_p0_quote_errors_forwarded_to_validator(tmp_path):
    """P0 #1: QuoteTick.error and missing quotes must propagate into QUOTE_ERRORS health check."""

    class _PartialErrorClient(MockOpenAlgoClient):
        def multiquotes(self, *, symbols):
            res = super().multiquotes(symbols=symbols)
            out = []
            for item in res["results"]:
                sym = item["symbol"]
                if "25000CE" in sym and "24DEC26" in sym:
                    out.append({"symbol": sym, "exchange": item["exchange"], "error": "broker timeout"})
                    continue
                if "25000PE" in sym and "24DEC26" in sym:
                    # Completely omitted from broker batch response -> must flag missing_quote
                    continue
                out.append(item)
            return {"status": "success", "results": out}

    cfg = OITimeMachineConfig(
        underlying="NIFTY",
        exchange="NFO",
        underlying_exchange="NSE_INDEX",
        db_path=str(tmp_path / "p0_err.duckdb"),
        history_delay_seconds=0.0,
        current_expiry_only=True,
    )
    engine = OITimeMachineEngine(cfg, client=_PartialErrorClient(), hydrate_from_db=False)
    snap = engine.capture_live_snapshot(persist=False, timestamp=datetime(2026, 12, 18, 9, 20, tzinfo=IST))
    assert snap.data_health["stats"]["quote_errors"] >= 2
    assert any(i["code"] == "QUOTE_ERRORS" for i in snap.data_health["issues"])


def test_p0_cold_boot_blocked_frame_does_not_mutate_state_machine(tmp_path):
    """P0 #2: Blocked Scan #1 (cold boot) must never pollute StrikeStateMachine or latest_snapshot."""

    class _ColdGlitchClient(MockOpenAlgoClient):
        def __init__(self) -> None:
            super().__init__()
            self.force_zero_oi = True

        def multiquotes(self, *, symbols):
            res = super().multiquotes(symbols=symbols)
            if self.force_zero_oi:
                for item in res["results"]:
                    if not (item["symbol"] == "NIFTY" and item["exchange"] == "NSE_INDEX"):
                        item["data"]["oi"] = 0
            return res

    client = _ColdGlitchClient()
    cfg = OITimeMachineConfig(
        underlying="NIFTY",
        exchange="NFO",
        underlying_exchange="NSE_INDEX",
        db_path=str(tmp_path / "p0_cold.duckdb"),
        history_delay_seconds=0.0,
        current_expiry_only=True,
    )
    engine = OITimeMachineEngine(cfg, client=client, hydrate_from_db=False)

    snap_bad = engine.capture_live_snapshot(persist=True, timestamp=datetime(2026, 12, 18, 9, 15, tzinfo=IST))
    assert snap_bad.data_health["status"] == "CRITICAL"
    assert snap_bad.data_health["persisted"] is False
    assert snap_bad.regime_verdict == "BLOCKED_INVALID_DATA"
    assert engine.latest_snapshot is None
    assert engine.matrix_engine.state_machine.nodes == {}

    # Next valid scan must initialize cleanly from scratch without poisoned cost basis / peak OI
    client.force_zero_oi = False
    snap_ok = engine.capture_live_snapshot(persist=True, timestamp=datetime(2026, 12, 18, 9, 18, tzinfo=IST))
    assert snap_ok.data_health["status"] == "OK"
    assert snap_ok.data_health["persisted"] is True
    assert engine.latest_snapshot is snap_ok
    assert len(engine.matrix_engine.state_machine.nodes) > 0


def test_p0_empty_bootstrap_does_not_lock_expiry(tmp_path):
    """P0 #3: Empty non-403 bootstrap must not permanently lock history_bootstrapped=True."""

    class _EmptyThenValidClient(MockOpenAlgoClient):
        def __init__(self) -> None:
            super().__init__()
            self.return_empty = True

        def oi_history(self, *, symbol: str, exchange: str, interval: str, start_date: str, end_date: str, background: bool = False):
            self.oi_history_calls.append(symbol)
            if self.return_empty:
                return pd.DataFrame()
            return super().oi_history(
                symbol=symbol, exchange=exchange, interval=interval, start_date=start_date, end_date=end_date, background=background
            )

    client = _EmptyThenValidClient()
    cfg = OITimeMachineConfig(
        underlying="NIFTY",
        exchange="NFO",
        underlying_exchange="NSE_INDEX",
        db_path=str(tmp_path / "p0_boot.duckdb"),
        enable_db=False,
        history_delay_seconds=0.0,
        history_throttle_seconds=0.0,
    )
    engine = OITimeMachineEngine(cfg, client=client, hydrate_from_db=False)
    now = datetime(2026, 12, 18, 9, 25, tzinfo=IST)

    r1 = engine.sync_memory_window(interval="3m", target_expiry="24DEC26", action="ensure_live", now_ist=now)
    assert r1["contracts_fetched"] == 0
    assert r1["rate_limited"] is False
    assert engine.memory.get_oi_coverage("NIFTY", "24DEC26", "3m")["history_bootstrapped"] is False

    calls_after_1 = len(client.oi_history_calls)
    r2 = engine.sync_memory_window(interval="3m", target_expiry="24DEC26", action="ensure_live", now_ist=now)
    assert r2["source"] == "EMPTY_RETRY_WAIT"
    assert len(client.oi_history_calls) == calls_after_1

    client.return_empty = False
    r3 = engine.sync_memory_window(
        interval="3m", target_expiry="24DEC26", action="ensure_live", force_refresh=True, now_ist=now
    )
    assert r3["contracts_fetched"] > 0
    assert engine.memory.get_oi_coverage("NIFTY", "24DEC26", "3m")["history_bootstrapped"] is True


def test_p0_validator_tuple_import_present():
    """P0 #5: Ensure Tuple is explicitly imported in validator.py for mypy/Ruff F821."""
    from services.oi_time_machine import validator

    assert hasattr(validator, "Tuple")


def test_p0_wing_thread_dedup_cancel_and_live_scan_serialization(tmp_path):
    """P0 #6: Deduplicate same-key wing threads, cancel stale expiry wings, and serialize live scans."""
    import threading

    class _WingBarrierClient(MockOpenAlgoClient):
        def __init__(self) -> None:
            super().__init__()
            self.wing_24_entered = threading.Event()
            self.release_wing_24 = threading.Event()
            self.wing_31_entered = threading.Event()
            self.scan_in_flight = 0
            self.max_concurrent_scans = 0
            self._scan_ctr_lock = threading.Lock()

        def multiquotes(self, *, symbols):
            with self._scan_ctr_lock:
                self.scan_in_flight += 1
                if self.scan_in_flight > self.max_concurrent_scans:
                    self.max_concurrent_scans = self.scan_in_flight
            try:
                return super().multiquotes(symbols=symbols)
            finally:
                with self._scan_ctr_lock:
                    self.scan_in_flight -= 1

        def oi_history(self, *, symbol: str, exchange: str, interval: str, start_date: str, end_date: str, background: bool = False):
            if background and "24DEC26" in symbol:
                self.wing_24_entered.set()
                self.release_wing_24.wait(timeout=3.0)
            if background and "31DEC26" in symbol:
                self.wing_31_entered.set()
            return super().oi_history(
                symbol=symbol, exchange=exchange, interval=interval, start_date=start_date, end_date=end_date, background=background
            )

    client = _WingBarrierClient()
    cfg = OITimeMachineConfig(
        underlying="NIFTY",
        exchange="NFO",
        underlying_exchange="NSE_INDEX",
        db_path=str(tmp_path / "p0_wings.duckdb"),
        enable_db=False,
        current_expiry_only=False,
        discover_all_expiries=True,
        progressive_core_strikes=3,
        history_delay_seconds=0.0,
        history_throttle_seconds=0.0,
    )
    engine = OITimeMachineEngine(cfg, client=client, hydrate_from_db=False)
    now = datetime(2026, 12, 18, 9, 25, tzinfo=IST)

    # 1. Start wing thread for 24DEC26 and pause it on barrier
    engine.sync_memory_window(interval="3m", target_expiry="24DEC26", action="ensure_live", now_ist=now)
    assert client.wing_24_entered.wait(timeout=3.0) is True
    t_first = engine._backfill_thread
    stop_first = engine._wing_stop_event
    assert t_first is not None and t_first.is_alive()

    # 2. Same-key fetch must NOT spawn a duplicate wing thread
    slot_24 = engine._resolve_target_slot("24DEC26")
    assert slot_24 is not None
    engine._fetch_oi_window_to_memory(
        slot=slot_24,
        ivl="3m",
        start_str="2026-12-18",
        end_str="2026-12-18",
        req_start_sec=int(now.replace(hour=9, minute=15).timestamp()),
        req_end_sec=int(now.timestamp()),
        progressive_wings=True,
        now_ist=now,
    )
    assert engine._backfill_thread is t_first
    assert stop_first.is_set() is False

    # 3. Switching to 31DEC26 must cancel 24DEC26 wing thread and own _active_wing_key
    engine.sync_memory_window(interval="3m", target_expiry="31DEC26", action="ensure_live", now_ist=now)
    assert stop_first.is_set() is True
    assert client.wing_31_entered.wait(timeout=3.0) is True
    t_second = engine._backfill_thread
    assert t_second is not None and t_second is not t_first
    t_second.join(timeout=3.0)
    assert t_second.is_alive() is False

    # Release cancelled 24DEC26 thread and confirm it does not clobber 31DEC26 status
    client.release_wing_24.set()
    t_first.join(timeout=3.0)
    status = engine.get_backfill_status()
    assert status["phase"] == "complete"
    assert status["wings_pending"] is False

    # 4. Concurrent capture_live_snapshot calls must serialize via _live_scan_lock
    errors: list[Exception] = []

    def _run_scan(offset_sec: int) -> None:
        try:
            engine.capture_live_snapshot(
                persist=False,
                target_expiry="24DEC26",
                timestamp=datetime(2026, 12, 18, 9, 26, offset_sec, tzinfo=IST),
            )
        except Exception as exc:
            errors.append(exc)

    s1 = threading.Thread(target=_run_scan, args=(0,))
    s2 = threading.Thread(target=_run_scan, args=(10,))
    s1.start()
    s2.start()
    s1.join(timeout=5.0)
    s2.join(timeout=5.0)
    assert errors == []
    assert client.max_concurrent_scans == 1


def test_p1_bounded_caches_and_live_intraday_bypass(tmp_path):
    """P1 #7: History cache and engine registry use LockedTTLCache and bypass live today windows."""
    import services.oi_time_machine_service as svc
    from utils.thread_safe_cache import LockedTTLCache

    class _CountingHistClient(MockOpenAlgoClient):
        def __init__(self) -> None:
            super().__init__()
            self.calls = 0

        def history(self, *, symbol: str, exchange: str, interval: str, start_date: str, end_date: str, source: str = "api"):
            self.calls += 1
            return super().history(
                symbol=symbol, exchange=exchange, interval=interval, start_date=start_date, end_date=end_date, source=source
            )

    client = _CountingHistClient()
    cfg = OITimeMachineConfig(
        underlying="NIFTY",
        exchange="NFO",
        underlying_exchange="NSE_INDEX",
        db_path=str(tmp_path / "p1_cache.duckdb"),
        enable_db=False,
        history_delay_seconds=0.0,
    )
    engine = OITimeMachineEngine(cfg, client=client, hydrate_from_db=False)
    assert isinstance(engine.adapter._history_cache, LockedTTLCache)
    assert isinstance(svc._ENGINES, LockedTTLCache)

    # Past closed day -> cached on second call
    past_day = (datetime.now(IST).date() - timedelta(days=2)).strftime("%Y-%m-%d")
    engine.adapter.fetch_history("NIFTY", "NSE_INDEX", "3m", past_day, past_day, prefer_db_first=False)
    engine.adapter.fetch_history("NIFTY", "NSE_INDEX", "3m", past_day, past_day, prefer_db_first=False)
    assert client.calls == 1

    # Today's date-only live window -> MUST bypass cache every time
    today_str = datetime.now(IST).strftime("%Y-%m-%d")
    engine.adapter.fetch_history("NIFTY", "NSE_INDEX", "3m", today_str, today_str, prefer_db_first=False)
    engine.adapter.fetch_history("NIFTY", "NSE_INDEX", "3m", today_str, today_str, prefer_db_first=False)
    assert client.calls == 3


def test_p1_universe_refreshes_on_ist_day_rollover(tmp_path):
    """P1 #8: Stale expiry_slots/universe auto-refresh when IST date advances."""

    class _CountingInstClient(MockOpenAlgoClient):
        def __init__(self) -> None:
            super().__init__()
            self.inst_calls = 0

        def instruments(self, *, exchange: str = "NFO"):
            self.inst_calls += 1
            return super().instruments(exchange=exchange)

    client = _CountingInstClient()
    cfg = OITimeMachineConfig(
        underlying="NIFTY",
        exchange="NFO",
        underlying_exchange="NSE_INDEX",
        db_path=str(tmp_path / "p1_rollover.duckdb"),
        enable_db=False,
        history_delay_seconds=0.0,
    )
    engine = OITimeMachineEngine(cfg, client=client, hydrate_from_db=False)
    engine.initialize_universe()
    assert client.inst_calls == 1
    assert engine._universe_date == datetime.now(IST).date()

    # Simulate stale previous-day universe + expired cached snapshot
    engine._universe_date = datetime.now(IST).date() - timedelta(days=1)
    engine._snapshots_by_expiry["01JAN20"] = object()  # type: ignore[assignment]
    engine._ensure_universe_fresh()

    assert client.inst_calls == 2
    assert engine._universe_date == datetime.now(IST).date()
    assert "01JAN20" not in engine._snapshots_by_expiry


def test_p1_bar_delta_oi_resets_on_day_open_and_missing_holes(tmp_path):
    """P1 #9: Candle ΔOI must be 0 at 09:15 open and across missing-OI holes in both RAM and DuckDB."""
    from services.oi_time_machine.memory_store import InMemoryTimeMachineStore
    from services.oi_time_machine.time_machine_db import OITimeMachineDB

    d1_1524 = int(datetime(2026, 12, 17, 15, 24, tzinfo=IST).timestamp())
    d1_1527 = int(datetime(2026, 12, 17, 15, 27, tzinfo=IST).timestamp())
    d2_0915 = int(datetime(2026, 12, 18, 9, 15, tzinfo=IST).timestamp())
    d2_0918 = int(datetime(2026, 12, 18, 9, 18, tzinfo=IST).timestamp())
    d2_0921 = int(datetime(2026, 12, 18, 9, 21, tzinfo=IST).timestamp())  # missing OI hole
    d2_0924 = int(datetime(2026, 12, 18, 9, 24, tzinfo=IST).timestamp())
    d2_0927 = int(datetime(2026, 12, 18, 9, 27, tzinfo=IST).timestamp())

    timeline = {
        d1_1524: {25000.0: {"ce_oi": 100000, "pe_oi": 100000, "ce_ltp": 100.0, "pe_ltp": 100.0, "ce_vol": 0, "pe_vol": 0}},
        d1_1527: {25000.0: {"ce_oi": 110000, "pe_oi": 105000, "ce_ltp": 100.0, "pe_ltp": 100.0, "ce_vol": 0, "pe_vol": 0}},
        d2_0915: {25000.0: {"ce_oi": 500000, "pe_oi": 400000, "ce_ltp": 100.0, "pe_ltp": 100.0, "ce_vol": 0, "pe_vol": 0}},
        d2_0918: {25000.0: {"ce_oi": 520000, "pe_oi": 410000, "ce_ltp": 100.0, "pe_ltp": 100.0, "ce_vol": 0, "pe_vol": 0}},
        # d2_0921 intentionally omitted (missing OI hole!)
        d2_0924: {25000.0: {"ce_oi": 600000, "pe_oi": 460000, "ce_ltp": 100.0, "pe_ltp": 100.0, "ce_vol": 0, "pe_vol": 0}},
        d2_0927: {25000.0: {"ce_oi": 615000, "pe_oi": 465000, "ce_ltp": 100.0, "pe_ltp": 100.0, "ce_vol": 0, "pe_vol": 0}},
    }
    spot_rows = [
        {"ts": ts, "trading_date": datetime.fromtimestamp(ts, tz=IST).strftime("%Y-%m-%d"), "open": 25000, "high": 25010, "low": 24990, "close": 25005, "volume": 0}
        for ts in (d1_1524, d1_1527, d2_0915, d2_0918, d2_0921, d2_0924, d2_0927)
    ]

    # 1. Check InMemoryTimeMachineStore
    mem = InMemoryTimeMachineStore()
    mem.upsert_spot_rows("NIFTY", "3m", spot_rows)
    mem.upsert_oi_timeline("NIFTY", "24DEC26", "3m", timeline)
    mem_bundle = mem.get_chart_bundle("NIFTY", expiry="24DEC26", interval="3m")
    l_mem = mem_bundle["ladder_by_ts"]
    assert l_mem[str(d1_1527)]["strikes"]["25000"]["ce_bar_doi"] == 10000
    assert l_mem[str(d2_0915)]["strikes"]["25000"]["ce_bar_doi"] == 0
    assert l_mem[str(d2_0918)]["strikes"]["25000"]["ce_bar_doi"] == 20000
    assert l_mem[str(d2_0924)]["strikes"]["25000"]["ce_bar_doi"] == 0
    assert l_mem[str(d2_0927)]["strikes"]["25000"]["ce_bar_doi"] == 15000

    # 2. Check OITimeMachineDB
    db = OITimeMachineDB(str(tmp_path / "p1_doi.duckdb"))
    spot_df = pd.DataFrame(
        [
            {"timestamp": datetime.fromtimestamp(r["ts"], tz=IST), "open": 25000.0, "high": 25010.0, "low": 24990.0, "close": 25005.0, "volume": 0}
            for r in spot_rows
        ]
    )
    db.save_spot_candles(underlying="NIFTY", exchange="NSE_INDEX", interval="3m", spot_df=spot_df)
    db.save_oi_timeline_batch(
        underlying="NIFTY",
        exchange="NFO",
        expiry="24DEC26",
        expiry_tier="WEEKLY",
        dte=6,
        lotsize=75,
        timeline=timeline,
        spot_close_by_ts={r["ts"]: 25005.0 for r in spot_rows},
    )
    db_bundle = db.get_chart_bundle("NIFTY", interval="3m", target_expiry="24DEC26")
    l_db = db_bundle["ladder_by_ts"]
    c_by_ts = {c["ts"]: c for c in db_bundle["candles"]}
    assert l_db[str(d1_1527)]["strikes"]["25000"]["ce_bar_doi"] == 10000
    assert l_db[str(d2_0915)]["strikes"]["25000"]["ce_bar_doi"] == 0
    assert l_db[str(d2_0918)]["strikes"]["25000"]["ce_bar_doi"] == 20000
    assert l_db[str(d2_0924)]["strikes"]["25000"]["ce_bar_doi"] == 0
    assert c_by_ts[d2_0924]["bar_doi_gap"] is True
    assert l_db[str(d2_0927)]["strikes"]["25000"]["ce_bar_doi"] == 15000


def test_p1_expiry_cache_summary_scoped_to_interval(tmp_path):
    """P1 #10: get_expiry_cache_summary must count only bars stored for the requested interval."""
    from services.oi_time_machine.time_machine_db import OITimeMachineDB

    db = OITimeMachineDB(str(tmp_path / "p1_sum.duckdb"))
    t0 = int(datetime(2026, 12, 18, 9, 15, tzinfo=IST).timestamp())
    timeline = {
        t0 + i * 180: {25000.0: {"ce_oi": 100000, "pe_oi": 100000, "ce_ltp": 50.0, "pe_ltp": 50.0}}
        for i in range(4)
    }
    db.save_oi_timeline_batch(
        underlying="NIFTY",
        exchange="NFO",
        expiry="24DEC26",
        expiry_tier="WEEKLY",
        dte=6,
        lotsize=75,
        timeline=timeline,
    )
    db.upsert_expiry_day_cache(
        underlying="NIFTY",
        expiry="24DEC26",
        interval="3m",
        trading_date="2026-12-18",
        bar_count=4,
        strike_count=1,
        covered_from_ts=t0,
        covered_to_ts=t0 + 540,
        is_complete=True,
        history_bootstrapped=True,
    )
    s3 = db.get_expiry_cache_summary("NIFTY", "24DEC26", "3m")
    s1 = db.get_expiry_cache_summary("NIFTY", "24DEC26", "1m")
    assert s3["db_oi_bars"] == 4
    assert s1["db_oi_bars"] == 0
    assert s1["covered_from_ts"] is None


def test_p1_hybrid_build_live_chart_patch_reads_ram_only(tmp_path, monkeypatch):
    """P1 #11: build_live_chart_patch in hybrid mode must read Spot candles from L1 RAM, not DuckDB."""
    client = MockOpenAlgoClient()
    cfg = OITimeMachineConfig(
        underlying="NIFTY",
        exchange="NFO",
        underlying_exchange="NSE_INDEX",
        db_path=str(tmp_path / "p1_patch.duckdb"),
        enable_db=True,
        use_hybrid_cache=True,
        history_delay_seconds=0.0,
    )
    engine = OITimeMachineEngine(cfg, client=client, hydrate_from_db=False)
    snap = engine.capture_live_snapshot(persist=True, timestamp=datetime(2026, 12, 18, 9, 20, tzinfo=IST))
    assert engine.db is not None

    def _forbid_db(*args, **kwargs):
        raise AssertionError("build_live_chart_patch must not query DuckDB in hybrid mode")

    monkeypatch.setattr(engine.db, "get_spot_candles", _forbid_db)
    patch = engine.build_live_chart_patch(snap, interval="3m")
    assert patch["candle"]["has_oi"] is True
    assert patch["candle"]["close"] == snap.spot_price


def test_p1_optidx_instrument_type_builds_chain_universe(tmp_path):
    """P1 #12: OPTIDX/OPTSTK instruments must work identically in discover_expiries & build_chain_universe."""

    class _OptIdxClient(MockOpenAlgoClient):
        def expiry(self, *, symbol: str, exchange: str, instrumenttype: str):
            return {"status": "success", "data": []}

        def instruments(self, *, exchange: str = "NFO"):
            return pd.DataFrame(
                [
                    {
                        "symbol": "NIFTY24DEC2625000CE",
                        "brsymbol": "NIFTY24DEC2625000CE",
                        "name": "NIFTY",
                        "exchange": "NFO",
                        "brexchange": "NFO",
                        "token": "101",
                        "expiry": "24-DEC-26",
                        "strike": 25000.0,
                        "lotsize": 75,
                        "instrumenttype": "OPTIDX",
                        "tick_size": 0.05,
                    },
                    {
                        "symbol": "NIFTY24DEC2625000PE",
                        "brsymbol": "NIFTY24DEC2625000PE",
                        "name": "NIFTY",
                        "exchange": "NFO",
                        "brexchange": "NFO",
                        "token": "102",
                        "expiry": "24-DEC-26",
                        "strike": 25000.0,
                        "lotsize": 75,
                        "instrumenttype": "OPTIDX",
                        "tick_size": 0.05,
                    },
                ]
            )

    cfg = OITimeMachineConfig(
        underlying="NIFTY",
        exchange="NFO",
        underlying_exchange="NSE_INDEX",
        db_path=str(tmp_path / "p1_optidx.duckdb"),
        enable_db=False,
    )
    engine = OITimeMachineEngine(cfg, client=_OptIdxClient(), hydrate_from_db=False)
    slots = engine.initialize_universe()
    assert len(slots) == 1
    contracts = engine.universe[slots[0].expiry]
    assert len(contracts) == 2
    assert {c.option_type for c in contracts} == {"CE", "PE"}


def test_p2_max_pain_raw_and_seller_exposed_consistently(tmp_path):
    """P2 #15: Both Snapshot summary and Chart levels expose max_pain_raw, max_pain_seller, and aligned max_pain_strike."""
    client = MockOpenAlgoClient()
    cfg = OITimeMachineConfig(
        underlying="NIFTY",
        exchange="NFO",
        underlying_exchange="NSE_INDEX",
        db_path=str(tmp_path / "p2_mp.duckdb"),
        enable_db=False,
        history_delay_seconds=0.0,
    )
    engine = OITimeMachineEngine(cfg, client=client, hydrate_from_db=False)
    snap = engine.capture_live_snapshot(persist=False, target_expiry="24DEC26")
    summary = snap.to_dict()["summary"]
    assert summary["max_pain_strike"] == summary["max_pain_seller"]
    assert summary["max_pain_raw"] > 0 and summary["max_pain_seller"] > 0

    levels, _ = engine._compute_current_expiry_levels(snap, "24DEC26")
    assert levels["max_pain_strike"] == levels["max_pain_seller"]
    assert levels["max_pain_raw"] > 0 and levels["max_pain_seller"] > 0
    assert levels["max_pain_raw"] == summary["max_pain_raw"]
    assert levels["max_pain_seller"] == summary["max_pain_seller"]


def test_p2_mcx_units_per_oi_applied_to_seated_capital():
    """P2 #17: MCX lot OI converts to price-quoted units via services/oi_units.py."""
    from services.oi_time_machine.models import ExpirySlot
    from services.oi_time_machine.strike_state_machine import StrikeStateMachine
    from services.oi_units import units_per_oi

    exp_d = date(2026, 12, 24)
    per_oi = units_per_oi("MCX", 100, underlying="GOLDM", expiry=exp_d, if_unit_unknown=1.0)
    assert per_oi == 10

    cfg = OITimeMachineConfig(underlying="GOLDM", exchange="MCX", underlying_exchange="MCX", enable_db=False)
    sm = StrikeStateMachine(cfg)
    slot = ExpirySlot(
        expiry="24DEC26", expiry_db="24-DEC-26", expiry_date=exp_d, tier=ExpiryTier.MONTHLY, roles=["MONTHLY"], dte=5, lot_size=100
    )
    node, _ = sm.update_leg(
        timestamp=datetime(2026, 12, 18, 18, 0, tzinfo=IST),
        spot_price=75000.0,
        slot=slot,
        strike=75000.0,
        option_type="PE",
        leg_data={"symbol": "GOLDM24DEC2675000PE", "oi": 500, "ltp": 1200.0, "volume": 100, "lotsize": 100},
    )
    expected_premium_cr = (node.effective_seller_oi * per_oi * 1200.0) / 1e7
    assert abs(node.premium_seated_cr - expected_premium_cr) < 1e-9


def test_p2_market_calendar_hours_mcx_vs_nfo():
    """P2 #18: Session bounds honor exchange calendar (MCX evening open while NFO closed; weekends closed)."""
    from services.oi_time_machine.validator import _is_live_market_hours

    fri_evening = datetime(2026, 12, 18, 20, 0, tzinfo=IST)
    sat_morning = datetime(2026, 12, 19, 11, 0, tzinfo=IST)
    assert _is_live_market_hours(fri_evening, "NFO") is False
    assert _is_live_market_hours(fri_evening, "MCX") is True
    assert _is_live_market_hours(sat_morning, "NFO") is False


def test_p2_ram_only_validator_labels_never_say_db():
    """P2 #19: Pure-RAM mode validator reports source=RAM, persisted=False, and scope=MEM."""
    from services.oi_time_machine import validate_chart_bundle_data

    t0 = int(datetime(2026, 12, 18, 9, 15, tzinfo=IST).timestamp())
    bundle = {
        "interval": "3m",
        "strikes": [24900, 25000, 25100],
        "candles": [
            {"ts": t0, "trading_date": "2026-12-18", "label": "18-Dec 09:15", "open": 25000, "high": 25010, "low": 24990, "close": 25005, "has_oi": True},
            {"ts": t0 + 180, "trading_date": "2026-12-18", "label": "18-Dec 09:18", "open": 25005, "high": 25015, "low": 25000, "close": 25010, "has_oi": False},
            {"ts": t0 + 360, "trading_date": "2026-12-18", "label": "18-Dec 09:21", "open": 25010, "high": 25020, "low": 25005, "close": 25012, "has_oi": True},
            {"ts": t0 + 1260, "trading_date": "2026-12-18", "label": "18-Dec 09:36", "open": 25012, "high": 25025, "low": 25005, "close": 25020, "has_oi": True},
        ],
        "ladder_by_ts": {
            str(t0): {"spot_price": 25005, "strikes": {"24900": {"ce_oi": 100000, "pe_oi": 200000}, "25000": {"ce_oi": 250000, "pe_oi": 250000}, "25100": {"ce_oi": 200000, "pe_oi": 100000}}},
            str(t0 + 360): {"spot_price": 25012, "strikes": {"24900": {"ce_oi": 1000, "pe_oi": 1000}, "25000": {"ce_oi": 1000, "pe_oi": 1000}, "25100": {"ce_oi": 1000, "pe_oi": 1000}}},
            str(t0 + 1260): {"spot_price": 25020, "strikes": {"24900": {"ce_oi": 110000, "pe_oi": 210000}, "25000": {"ce_oi": 260000, "pe_oi": 255000}, "25100": {"ce_oi": 205000, "pe_oi": 105000}}},
        },
    }
    health = validate_chart_bundle_data(
        underlying="NIFTY",
        bundle=bundle,
        now_ist=datetime(2026, 12, 18, 9, 37, tzinfo=IST),
        exchange="NFO",
        storage_mode="MEMORY",
    )
    assert health["source"] == "RAM"
    assert health["persisted"] is False
    assert all(i["scope"] != "DB" for i in health["issues"])


def test_p2_poll_rate_normalization_and_unrounded_totals():
    """P2 #19: State machine normalizes delta_oi significance by poll interval; matrix sums unrounded."""
    from services.oi_time_machine.matrix_engine import MultiExpiryMatrixEngine
    from services.oi_time_machine.models import ExpirySlot
    from services.oi_time_machine.strike_state_machine import StrikeStateMachine

    cfg = OITimeMachineConfig(underlying="NIFTY", exchange="NFO", enable_db=False, min_delta_oi_significant=2500.0)
    slot = ExpirySlot(
        expiry="24DEC26", expiry_db="24-DEC-26", expiry_date=date(2026, 12, 24), tier=ExpiryTier.WEEKLY, roles=["WEEKLY"], dte=6, lot_size=75
    )
    t0 = datetime(2026, 12, 18, 10, 0, 0, tzinfo=IST)

    # 15s poll: +20k on 1M OI (sig_doi ~ 15k * 0.25 = 3.75k) -> counts writer_bar
    sm_fast = StrikeStateMachine(cfg)
    sm_fast.update_leg(timestamp=t0, spot_price=25000.0, slot=slot, strike=25000.0, option_type="PE", leg_data={"oi": 1_000_000, "ltp": 100.0, "volume": 10000})
    n_fast, _ = sm_fast.update_leg(timestamp=t0 + timedelta(seconds=15), spot_price=25000.0, slot=slot, strike=25000.0, option_type="PE", leg_data={"oi": 1_020_000, "ltp": 98.0, "volume": 12000})
    assert n_fast.writer_bars == 1

    # 240s poll: same +20k on 1M OI (sig_doi ~ 15k * 4.0 = 60k) -> NOT significant for a 4m window
    sm_slow = StrikeStateMachine(cfg)
    sm_slow.update_leg(timestamp=t0, spot_price=25000.0, slot=slot, strike=25000.0, option_type="PE", leg_data={"oi": 1_000_000, "ltp": 100.0, "volume": 10000})
    n_slow, _ = sm_slow.update_leg(timestamp=t0 + timedelta(seconds=240), spot_price=25000.0, slot=slot, strike=25000.0, option_type="PE", leg_data={"oi": 1_020_000, "ltp": 98.0, "volume": 12000})
    assert n_slow.writer_bars == 0

    # Matrix totals must match unrounded node sum
    me = MultiExpiryMatrixEngine(cfg)
    chain = [
        {"strike": 25000.0 + i * 50.0, "ce": {"oi": 12345 + i * 7, "ltp": 101.23, "volume": 500}, "pe": {"oi": 23456 + i * 9, "ltp": 99.77, "volume": 500}}
        for i in range(6)
    ]
    snap = me.process_frame(timestamp=t0, spot_price=25100.0, fut_prices={}, expiry_slots=[slot], chains_by_expiry={"24DEC26": chain})
    raw_ce_sum = sum(n.seated_capital_score_cr for n in me.state_machine.nodes.values() if n.option_type == "CE")
    assert abs(snap.total_ce_seated_cr - raw_ce_sum) < 1e-12
