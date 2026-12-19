# -*- coding: utf-8 -*-
"""
Data Integrity Validator for Live Quotes and DuckDB Stored OI History.

Detects missing candles, dropped/errored broker batches, fake zero-OI glitches,
negative/corrupted values, missing ATM strikes, single-bar OI discontinuity
spikes, and stale market-hour feeds before broken data misleads the UI or
pollutes DuckDB history.
"""

from __future__ import annotations

import math
from collections import Counter
from datetime import date, datetime, time as dtime
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

from .models import ExpirySlot, OITimeMachineSnapshot

IST = ZoneInfo("Asia/Kolkata")
_CALENDAR_EXCHANGE_MAP: Dict[str, str] = {
    "NSE_INDEX": "NSE",
    "BSE_INDEX": "BSE",
    "NSE": "NSE",
    "BSE": "BSE",
    "NFO": "NFO",
    "BFO": "BFO",
    "MCX": "MCX",
    "CDS": "CDS",
    "BCD": "BCD",
}

INTERVAL_SECONDS: Dict[str, int] = {
    "1m": 60,
    "3m": 180,
    "5m": 300,
    "10m": 600,
    "15m": 900,
    "30m": 1800,
    "1h": 3600,
}


def get_exchange_session_bounds(query_date: date, exchange: str = "NFO") -> Optional[Tuple[datetime, datetime]]:
    """
    Resolve effective IST trading session (start_dt, end_dt) from OpenAlgo's
    `database.market_calendar_db`. Honors exchange holidays, Muhurat/special
    sessions, and MCX evening hours. Falls back to exchange-specific weekday
    defaults only when the market calendar table cannot be queried (e.g., an
    isolated test environment with uninitialized SQLite).
    """
    cal_exch = _CALENDAR_EXCHANGE_MAP.get((exchange or "NFO").strip().upper(), "NFO")
    try:
        from database.market_calendar_db import (
            _session_window_from_db,
            get_effective_session_window,
            ist_midnight_ms,
        )

        win = get_effective_session_window(query_date, cal_exch)
        if win is None:
            # get_effective_session_window() returns None both for closed days AND
            # on DB errors; probe directly so missing tables raise into fallback.
            win = _session_window_from_db(query_date, cal_exch, ist_midnight_ms(query_date))
        if win is None:
            return None
        start_dt = datetime.fromtimestamp(int(win["start_ms"]) / 1000.0, tz=IST)
        end_dt = datetime.fromtimestamp(int(win["end_ms"]) / 1000.0, tz=IST)
        return start_dt, end_dt
    except Exception:
        if query_date.weekday() >= 5:
            return None
        if cal_exch == "MCX":
            return (
                datetime(query_date.year, query_date.month, query_date.day, 9, 0, tzinfo=IST),
                datetime(query_date.year, query_date.month, query_date.day, 23, 55, tzinfo=IST),
            )
        return (
            datetime(query_date.year, query_date.month, query_date.day, 9, 15, tzinfo=IST),
            datetime(query_date.year, query_date.month, query_date.day, 15, 30, tzinfo=IST),
        )


def _is_live_market_hours(dt_val: datetime, exchange: str = "NFO") -> bool:
    dt_ist = dt_val.astimezone(IST) if dt_val.tzinfo else dt_val.replace(tzinfo=IST)
    bounds = get_exchange_session_bounds(dt_ist.date(), exchange)
    if bounds is None:
        return False
    start_dt, end_dt = bounds
    return start_dt <= dt_ist <= end_dt


def _infer_strike_step(strikes: List[float]) -> float:
    if len(strikes) < 2:
        return 50.0
    s = sorted(set(strikes))
    diffs = [round(s[i] - s[i - 1], 4) for i in range(1, len(s)) if s[i] - s[i - 1] > 0]
    if not diffs:
        return 50.0
    most_common, _ = Counter(diffs).most_common(1)[0]
    return float(most_common)


def _overall_status(issues: List[Dict[str, Any]]) -> str:
    if any(i.get("severity") == "CRITICAL" for i in issues):
        return "CRITICAL"
    if any(i.get("severity") == "WARN" for i in issues):
        return "WARN"
    return "OK"


def validate_live_snapshot_frame(
    *,
    timestamp: datetime,
    spot_price: float,
    expiry_slots: List[ExpirySlot],
    chains_by_expiry: Dict[str, List[Dict[str, Any]]],
    prev_snapshot: Optional[OITimeMachineSnapshot] = None,
    exchange: str = "NFO",
) -> Dict[str, Any]:
    """
    Validate incoming live Spot + Current/Multi-Expiry chain frame BEFORE
    persisting it to DuckDB. Sets `persisted=False` if critical corruption or a
    fake zero-OI drop is detected so bad frames never overwrite DB history.
    """
    dt_ist = timestamp.astimezone(IST) if timestamp.tzinfo else timestamp.replace(tzinfo=IST)
    issues: List[Dict[str, Any]] = []
    stats: Dict[str, Any] = {
        "spot_price": float(spot_price) if math.isfinite(spot_price) else 0.0,
        "strikes_count": 0,
        "quote_errors": 0,
        "zero_glitch_strikes": 0,
        "negative_values": 0,
        "zero_ltp_with_oi": 0,
    }

    if not math.isfinite(spot_price) or spot_price <= 0:
        issues.append(
            {
                "severity": "CRITICAL",
                "scope": "LIVE",
                "code": "SPOT_INVALID",
                "title": "Invalid Live Spot Price",
                "detail": f"Broker returned invalid Spot price ({spot_price}); live frame blocked from DB.",
            }
        )

    if (
        prev_snapshot is not None
        and prev_snapshot.spot_price > 0
        and math.isfinite(spot_price)
        and spot_price > 0
    ):
        pct_jump = abs(spot_price - prev_snapshot.spot_price) / prev_snapshot.spot_price
        if pct_jump > 0.12:
            issues.append(
                {
                    "severity": "CRITICAL",
                    "scope": "LIVE",
                    "code": "SPOT_JUMP_ANOMALY",
                    "title": "Suspicious Live Spot Spike",
                    "detail": (
                        f"Spot jumped {pct_jump * 100:.1f}% in one scan "
                        f"({prev_snapshot.spot_price:.2f} -> {spot_price:.2f}); frame blocked."
                    ),
                }
            )

    primary_exp = expiry_slots[0].expiry if expiry_slots else (next(iter(chains_by_expiry.keys()), ""))
    rows = chains_by_expiry.get(primary_exp, []) if primary_exp else []
    stats["strikes_count"] = len(rows)

    if not expiry_slots or not rows:
        issues.append(
            {
                "severity": "CRITICAL",
                "scope": "LIVE",
                "code": "EMPTY_CHAIN",
                "title": "Missing Option Chain Data",
                "detail": "Current expiry returned 0 option strikes from broker.",
            }
        )
        return {
            "status": "CRITICAL",
            "source": "LIVE",
            "checked_at": dt_ist.isoformat(),
            "persisted": False,
            "summary": issues[0]["detail"],
            "stats": stats,
            "issues": issues,
        }

    corridor = max(300.0, spot_price * 0.025) if spot_price > 0 else 500.0
    near_atm_rows: List[Dict[str, Any]] = []
    nonzero_oi_strikes = 0
    all_strikes: List[float] = []
    in_market = _is_live_market_hours(dt_ist, exchange)

    for r in rows:
        k = float(r.get("strike") or 0.0)
        all_strikes.append(k)
        ce = r.get("ce") or {}
        pe = r.get("pe") or {}
        is_near = spot_price <= 0 or abs(k - spot_price) <= corridor
        if is_near:
            near_atm_rows.append(r)

        ce_oi = float(ce.get("oi") or 0.0)
        pe_oi = float(pe.get("oi") or 0.0)
        ce_ltp = float(ce.get("ltp") or 0.0)
        pe_ltp = float(pe.get("ltp") or 0.0)
        ce_vol = float(ce.get("volume") or 0.0)
        pe_vol = float(pe.get("volume") or 0.0)

        if ce_oi > 0 or pe_oi > 0:
            nonzero_oi_strikes += 1

        if ce_oi < 0 or pe_oi < 0 or ce_ltp < 0 or pe_ltp < 0 or ce_vol < 0 or pe_vol < 0:
            stats["negative_values"] += 1

        if ce.get("error"):
            stats["quote_errors"] += 1
        if pe.get("error"):
            stats["quote_errors"] += 1

        if in_market and is_near:
            if ce_oi > 0 and ce_ltp <= 0:
                stats["zero_ltp_with_oi"] += 1
            if pe_oi > 0 and pe_ltp <= 0:
                stats["zero_ltp_with_oi"] += 1

    if stats["negative_values"] > 0:
        issues.append(
            {
                "severity": "CRITICAL",
                "scope": "LIVE",
                "code": "NEGATIVE_VALUE",
                "title": "Corrupted Negative Values",
                "detail": f"Detected {stats['negative_values']} strikes with negative OI/price/volume.",
            }
        )

    if nonzero_oi_strikes == 0 and spot_price > 0:
        stats["zero_glitch_strikes"] = len(rows)
        issues.append(
            {
                "severity": "CRITICAL",
                "scope": "LIVE",
                "code": "ZERO_OI_GLITCH",
                "title": "All-Zero Live OI Feed",
                "detail": f"All {len(rows)} strikes returned 0 OI; fake zero snapshot blocked from DB.",
            }
        )

    # Check if previous frame had heavy near-ATM OI that suddenly vanished to 0 across strikes
    if prev_snapshot is not None and spot_price > 0 and nonzero_oi_strikes > 0:
        prev_near_oi: Dict[float, float] = {}
        for pr in prev_snapshot.strike_rows:
            if abs(pr.strike - spot_price) <= corridor:
                cell = pr.by_tier.get(primary_exp) if pr.by_tier else None
                tot = (
                    float(cell.get("ce_oi", 0) or 0) + float(cell.get("pe_oi", 0) or 0)
                    if cell
                    else (pr.raw_ce_oi + pr.raw_pe_oi)
                )
                if tot >= 10_000:
                    prev_near_oi[pr.strike] = tot

        if len(prev_near_oi) >= 3:
            cur_by_k = {float(r.get("strike") or 0.0): r for r in rows}
            dropped = 0
            for k in prev_near_oi:
                cur_r = cur_by_k.get(k)
                if cur_r is None:
                    dropped += 1
                else:
                    c_oi = float((cur_r.get("ce") or {}).get("oi") or 0.0)
                    p_oi = float((cur_r.get("pe") or {}).get("oi") or 0.0)
                    if c_oi == 0 and p_oi == 0:
                        dropped += 1
            if dropped / len(prev_near_oi) >= 0.6:
                stats["zero_glitch_strikes"] = dropped
                issues.append(
                    {
                        "severity": "CRITICAL",
                        "scope": "LIVE",
                        "code": "ZERO_OI_GLITCH",
                        "title": "Sudden Zero-OI Batch Glitch",
                        "detail": (
                            f"{dropped}/{len(prev_near_oi)} active near-ATM strikes suddenly dropped to 0 OI; "
                            "snapshot blocked to avoid fake short-covering signal."
                        ),
                    }
                )

    # Near-ATM broker quote error check
    if near_atm_rows:
        near_err_legs = sum(
            (1 if (r.get("ce") or {}).get("error") else 0) + (1 if (r.get("pe") or {}).get("error") else 0)
            for r in near_atm_rows
        )
        near_total_legs = len(near_atm_rows) * 2
        if near_err_legs > 0:
            sev = "CRITICAL" if (near_err_legs / max(1, near_total_legs)) >= 0.4 else "WARN"
            issues.append(
                {
                    "severity": sev,
                    "scope": "LIVE",
                    "code": "QUOTE_ERRORS",
                    "title": "Broker Quote Failures Near ATM",
                    "detail": f"{near_err_legs}/{near_total_legs} near-ATM option legs returned quote error.",
                }
            )
    elif stats["quote_errors"] > 0:
        issues.append(
            {
                "severity": "WARN",
                "scope": "LIVE",
                "code": "QUOTE_ERRORS",
                "title": "Outer Strike Quote Errors",
                "detail": f"{stats['quote_errors']} outer option legs returned quote errors.",
            }
        )

    if spot_price > 0 and all_strikes:
        step = _infer_strike_step(all_strikes)
        nearest_dist = min(abs(k - spot_price) for k in all_strikes)
        if nearest_dist > step * 1.5 or len(near_atm_rows) < 3:
            issues.append(
                {
                    "severity": "WARN",
                    "scope": "LIVE",
                    "code": "MISSING_ATM_STRIKE",
                    "title": "Missing Near-ATM Strikes",
                    "detail": f"Nearest strike is {nearest_dist:.0f} pts from Spot ({len(near_atm_rows)} near-ATM strikes present).",
                }
            )

    if stats["zero_ltp_with_oi"] >= 2:
        issues.append(
            {
                "severity": "WARN",
                "scope": "LIVE",
                "code": "ZERO_LTP_WITH_OI",
                "title": "Zero LTP on Active Strikes",
                "detail": f"{stats['zero_ltp_with_oi']} near-ATM option legs show OI > 0 but LTP = 0 during market hours.",
            }
        )

    status = _overall_status(issues)
    # Refuse DB write on clear corruption/fake-zero glitch (unless DB isn't affected by partial outer errors)
    block_codes = {"SPOT_INVALID", "SPOT_JUMP_ANOMALY", "EMPTY_CHAIN", "ZERO_OI_GLITCH", "NEGATIVE_VALUE"}
    persisted = not any(i["code"] in block_codes for i in issues)

    summary = (
        f"Live chain verified: {len(rows)} strikes checked ({primary_exp})."
        if status == "OK"
        else "; ".join(i["title"] for i in issues[:3])
    )
    return {
        "status": status,
        "source": "LIVE",
        "checked_at": dt_ist.isoformat(),
        "persisted": persisted,
        "summary": summary,
        "stats": stats,
        "issues": issues,
    }


def validate_chart_bundle_data(
    *,
    underlying: str,
    bundle: Dict[str, Any],
    snapshot_health: Optional[Dict[str, Any]] = None,
    now_ist: Optional[datetime] = None,
    exchange: str = "NFO",
    storage_mode: str = "DB",
) -> Dict[str, Any]:
    """
    Validate Spot candles + per-candle strike OI bundle for gaps, missing ATM
    strikes, single-bar OI glitch spikes, negative values, and market-hour
    staleness. Labels scope/source truthfully for MEMORY vs HYBRID/DB modes.
    """
    cur_now = (now_ist.astimezone(IST) if now_ist and now_ist.tzinfo else (now_ist.replace(tzinfo=IST) if now_ist else datetime.now(IST)))
    mode = (storage_mode or "DB").strip().upper()
    is_ram_only = mode == "MEMORY"
    scope_lbl = "MEM" if is_ram_only else "DB"
    source_lbl = "RAM" if is_ram_only else ("HYBRID" if mode == "HYBRID" else "DB")
    store_name = "memory cache" if is_ram_only else "DuckDB"
    ivl = str(bundle.get("interval", "3m") or "3m").strip()
    step_sec = INTERVAL_SECONDS.get(ivl, 180)
    candles = bundle.get("candles") or []
    ladder_by_ts = bundle.get("ladder_by_ts") or {}

    issues: List[Dict[str, Any]] = []
    stats: Dict[str, Any] = {
        "candles_checked": len(candles),
        "oi_candles": 0,
        "missing_oi_candles": 0,
        "oi_holes": 0,
        "spot_gaps": 0,
        "corrupted_oi_bars": 0,
        "oi_spike_anomalies": 0,
        "negative_values": 0,
    }

    if not candles:
        issues.append(
            {
                "severity": "WARN",
                "scope": "MEM",
                "code": "NO_SPOT_CANDLES",
                "title": "No Chart Candles Loaded",
                "detail": f"No Spot candles in cache for {underlying} ({ivl}). Click Sync Live or scroll/load.",
            }
        )
    else:
        latest_day = str(candles[-1].get("trading_date") or "")
        day_candles = [c for c in candles if str(c.get("trading_date") or "") == latest_day] if latest_day else candles

        # 1. Spot OHLC validity + timestamp gaps on latest trading session
        invalid_ohlc = 0
        last_session_ts: Optional[int] = None
        last_gap_label = ""
        for c in candles:
            o = float(c.get("open") or 0)
            h = float(c.get("high") or 0)
            l = float(c.get("low") or 0)
            cl = float(c.get("close") or 0)
            if o <= 0 or h <= 0 or l <= 0 or cl <= 0 or h < l:
                invalid_ohlc += 1

        session_bounds_cache: Dict[date, Optional[Tuple[datetime, datetime]]] = {}
        for c in day_candles:
            ts_v = int(c.get("ts") or 0)
            dt_c = datetime.fromtimestamp(ts_v, tz=IST)
            d_key = dt_c.date()
            if d_key not in session_bounds_cache:
                session_bounds_cache[d_key] = get_exchange_session_bounds(d_key, exchange)
            bounds = session_bounds_cache[d_key]
            if bounds is not None and bounds[0] <= dt_c <= bounds[1]:
                if last_session_ts is not None and (ts_v - last_session_ts) > int(step_sec * 1.6):
                    stats["spot_gaps"] += 1
                    last_gap_label = str(c.get("label") or dt_c.strftime("%d-%b %H:%M"))
                last_session_ts = ts_v

        if invalid_ohlc > 0:
            stats["negative_values"] += invalid_ohlc
            issues.append(
                {
                    "severity": "CRITICAL",
                    "scope": scope_lbl,
                    "code": "SPOT_INVALID_CANDLE",
                    "title": f"Invalid OHLC Candles in {store_name}",
                    "detail": f"{invalid_ohlc} Spot candles have zero/negative price or high < low.",
                }
            )

        if stats["spot_gaps"] > 0:
            issues.append(
                {
                    "severity": "WARN",
                    "scope": scope_lbl,
                    "code": "SPOT_GAP",
                    "title": "Spot Candle Time Gap",
                    "detail": f"{stats['spot_gaps']} missing {ivl} Spot bar gap(s) in {latest_day} (latest around {last_gap_label} IST).",
                }
            )

        # 2. Missing Option OI coverage & interior OI holes in latest trading session
        oi_indices = [idx for idx, c in enumerate(day_candles) if c.get("has_oi")]
        missing_today = [c for c in day_candles if not c.get("has_oi")]
        stats["oi_candles"] = sum(1 for c in candles if c.get("has_oi"))
        stats["missing_oi_candles"] = len(missing_today)

        if oi_indices:
            first_i, last_i = oi_indices[0], oi_indices[-1]
            holes = sum(1 for idx in range(first_i + 1, last_i) if not day_candles[idx].get("has_oi"))
            stats["oi_holes"] = holes
            if holes > 0:
                issues.append(
                    {
                        "severity": "WARN",
                        "scope": scope_lbl,
                        "code": "OI_HOLE",
                        "title": "Missing Option OI Interior Gap",
                        "detail": f"{holes} candle(s) on {latest_day} have Spot price but missing Option OI between filled bars.",
                    }
                )
        elif day_candles:
            issues.append(
                {
                    "severity": "WARN",
                    "scope": "MEM",
                    "code": "MISSING_BAR_OI",
                    "title": "No Historical OI Loaded Today",
                    "detail": f"{len(day_candles)} Spot candles loaded for {latest_day} with 0 Option OI bars — sync or scroll left to fetch.",
                }
            )

        # 3. Validate each OI bucket for missing ATM strikes, negative OI, or 0-drop spike anomalies
        prev_bucket_day: Optional[str] = None
        oi_series_totals: List[Tuple[str, int, str]] = []  # (day, total_oi, label)
        for c in candles:
            if not c.get("has_oi"):
                continue
            bkt = ladder_by_ts.get(str(c.get("ts")))
            if not bkt or not isinstance(bkt.get("strikes"), dict) or not bkt["strikes"]:
                stats["corrupted_oi_bars"] += 1
                continue
            strikes_map = bkt["strikes"]
            spot_ref = float(bkt.get("spot_price") or c.get("close") or 0.0)
            b_day = str(c.get("trading_date") or "")

            neg_found = False
            near_cnt = 0
            near_nonzero = 0
            tot_oi = 0
            corridor = max(300.0, spot_ref * 0.025) if spot_ref > 0 else 500.0

            for k_str, row in strikes_map.items():
                ce_oi = int(row.get("ce_oi") or 0)
                pe_oi = int(row.get("pe_oi") or 0)
                if ce_oi < 0 or pe_oi < 0:
                    neg_found = True
                tot_oi += max(0, ce_oi) + max(0, pe_oi)
                try:
                    k_val = float(k_str)
                except (TypeError, ValueError):
                    k_val = 0.0
                if spot_ref <= 0 or abs(k_val - spot_ref) <= corridor:
                    near_cnt += 1
                    if ce_oi > 0 or pe_oi > 0:
                        near_nonzero += 1

            if neg_found:
                stats["negative_values"] += 1

            if len(strikes_map) < 3 or near_nonzero == 0:
                stats["corrupted_oi_bars"] += 1

            if prev_bucket_day != b_day:
                oi_series_totals = []
                prev_bucket_day = b_day
            oi_series_totals.append((b_day, tot_oi, str(c.get("label") or "")))
            if len(oi_series_totals) >= 3:
                _, prev2_oi, _ = oi_series_totals[-3]
                _, mid_oi, mid_lbl = oi_series_totals[-2]
                _, cur_oi, _ = oi_series_totals[-1]
                if prev2_oi > 50_000 and cur_oi > 50_000 and mid_oi < prev2_oi * 0.15 and mid_oi < cur_oi * 0.25:
                    stats["oi_spike_anomalies"] += 1
                    issues.append(
                        {
                            "severity": "CRITICAL",
                            "scope": scope_lbl,
                            "code": "OI_SPIKE_ANOMALY",
                            "title": f"Fake 1-Bar OI Drop Glitch in {store_name}",
                            "detail": f"Option OI collapsed >85% at {mid_lbl} IST then snapped back on next candle.",
                        }
                    )

        if stats["corrupted_oi_bars"] > 0:
            issues.append(
                {
                    "severity": "WARN",
                    "scope": scope_lbl,
                    "code": "CORRUPTED_ATM_BAR",
                    "title": "Incomplete ATM Strikes in Stored Bars",
                    "detail": f"{stats['corrupted_oi_bars']} stored OI bar(s) are missing ATM strikes or carry zero near-ATM OI.",
                }
            )

        if stats["negative_values"] > 0 and invalid_ohlc == 0:
            issues.append(
                {
                    "severity": "CRITICAL",
                    "scope": scope_lbl,
                    "code": "NEGATIVE_DB_VALUE",
                    "title": f"Negative OI Values in {store_name}",
                    "detail": f"{stats['negative_values']} candle(s) in {store_name} contain negative OI values.",
                }
            )

        # 4. Live market hours staleness check (exchange calendar aware)
        if oi_indices and _is_live_market_hours(cur_now, exchange):
            last_oi_c = day_candles[oi_indices[-1]]
            last_oi_ts = int(last_oi_c.get("ts") or 0)
            last_oi_date = datetime.fromtimestamp(last_oi_ts, tz=IST).date() if last_oi_ts else None
            if last_oi_date == cur_now.date():
                age_sec = int(cur_now.timestamp()) - last_oi_ts
                if age_sec > 240:
                    mins = age_sec // 60
                    issues.append(
                        {
                            "severity": "WARN",
                            "scope": scope_lbl,
                            "code": "STALE_LIVE_DATA",
                            "title": "Stale Live OI Data",
                            "detail": f"Latest stored OI candle is {mins}m old during active market hours.",
                        }
                    )

    # Surface active Angel rate-limit cooldown if scroll/sync was throttled
    if bundle.get("rate_limited"):
        issues.insert(
            0,
            {
                "severity": "WARN",
                "scope": "BROKER",
                "code": "RATE_LIMIT_COOLDOWN",
                "title": "Rate-Limit Throttle Cooldown",
                "detail": "Broker history API hit 403 throttling; paused ~12s cleanly to protect session. Cached bars remain visible.",
            },
        )

    # Merge any active live validation issues
    if snapshot_health and isinstance(snapshot_health.get("issues"), list):
        seen = {(i["scope"], i["code"]) for i in issues}
        for live_issue in snapshot_health["issues"]:
            sig = (live_issue.get("scope", "LIVE"), live_issue.get("code", ""))
            if sig not in seen:
                issues.insert(0, live_issue)
                seen.add(sig)
        if snapshot_health.get("stats"):
            stats["live_quote_errors"] = snapshot_health["stats"].get("quote_errors", 0)
            stats["live_zero_glitch"] = snapshot_health["stats"].get("zero_glitch_strikes", 0)

    status = _overall_status(issues)
    summary = (
        f"Verified {stats['oi_candles']}/{stats['candles_checked']} bars with clean Spot + Option OI."
        if status == "OK"
        else "; ".join(i["title"] for i in issues[:3])
    )
    return {
        "status": status,
        "source": snapshot_health.get("source", source_lbl) if snapshot_health else source_lbl,
        "checked_at": cur_now.isoformat(),
        "persisted": False if is_ram_only else (snapshot_health.get("persisted", True) if snapshot_health else True),
        "summary": summary,
        "stats": stats,
        "issues": issues,
    }
