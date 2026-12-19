"""
OI Time Machine Blueprint

Serves hybrid L1 (in-memory) + L2 (DuckDB) OI Time Machine endpoints for the
React page at ``/oitimemachine`` (registered in ``blueprints/react_app.py``).

Endpoints:
    POST /oitimemachine/api/scan        - Live scan for the selected expiry
    POST /oitimemachine/api/snapshot    - Latest cached or as_of snapshot
    POST /oitimemachine/api/timestamps  - Recorded timestamps for replay
    POST /oitimemachine/api/strike      - Per-strike state machine details
    POST /oitimemachine/api/backfill    - Sync past option OI into RAM + DuckDB
    POST /oitimemachine/api/chart       - 1m/3m/5m Spot OHLC + expiry OI & scroll-left
"""

import re
from typing import Any

from flask import Blueprint, Response, jsonify, request, session
from flask_cors import cross_origin

from database.auth_db import get_api_key_for_tradingview
from services.oi_time_machine_service import (
    get_chart_view,
    get_snapshot_view,
    get_strike_state_view,
    get_timeline_timestamps,
    run_historical_backfill,
    run_live_scan,
)
from utils.logging import get_logger
from utils.session import check_session_validity

logger = get_logger(__name__)

oi_time_machine_bp = Blueprint("oi_time_machine_bp", __name__, url_prefix="/")

ALLOWED_CHART_INTERVALS = {"1m", "3m", "5m"}
ALLOWED_BACKFILL_INTERVALS = {"1m", "3m", "5m", "10m", "15m", "30m", "1h"}
ALLOWED_EXPIRY_TIERS = {"CURRENT", "WEEKLY", "MONTHLY", "QUARTERLY", "ALL"}
ALLOWED_CHART_ACTIONS = {"ensure_live", "scroll_left", "load"}

_UNDERLYING_RE = re.compile(r"^[A-Z0-9]+$")
_EXCHANGE_RE = re.compile(r"^[A-Z0-9_]+$")
_EXPIRY_RE = re.compile(r"^[A-Z0-9-]+$")


def _bad_request(message: str) -> tuple[Response, int]:
    return jsonify({"status": "error", "message": message}), 400


def _read_bool(data: dict[str, Any], key: str, default: bool) -> tuple[bool, str | None]:
    if key not in data:
        return default, None
    val = data[key]
    if not isinstance(val, bool):
        return default, f"{key} must be a boolean"
    return val, None


def _read_int(
    data: dict[str, Any], key: str, default: int, *, minimum: int, maximum: int
) -> tuple[int, str | None]:
    if key not in data:
        return default, None
    val = data[key]
    if isinstance(val, bool) or not isinstance(val, int):
        return default, f"{key} must be an integer"
    if val < minimum or val > maximum:
        return default, f"{key} must be between {minimum} and {maximum}"
    return val, None


def _read_expiry(data: dict[str, Any]) -> tuple[str | None, str | None]:
    if "expiry" in data and data["expiry"] is not None:
        raw = data["expiry"]
    elif "target_expiry" in data and data["target_expiry"] is not None:
        raw = data["target_expiry"]
    else:
        return None, None

    if not isinstance(raw, str):
        return None, "expiry must be a string"
    cleaned = raw.strip().upper()[:20]
    if not cleaned:
        return None, None
    if not _EXPIRY_RE.match(cleaned):
        return None, "Invalid expiry format"
    return cleaned, None


def _auth_and_base_params() -> (
    tuple[str, str, str, dict[str, Any], None] | tuple[None, None, None, None, tuple[Response, int]]
):
    login_username = session.get("user")
    if not login_username:
        return None, None, None, None, (jsonify({"status": "error", "message": "Authentication required"}), 401)

    api_key = get_api_key_for_tradingview(login_username)
    if not api_key:
        return (
            None,
            None,
            None,
            None,
            (
                jsonify(
                    {
                        "status": "error",
                        "message": "API key not configured. Please generate an API key in /apikey",
                    }
                ),
                401,
            ),
        )

    raw_body = request.get_json(silent=True)
    if raw_body is None:
        data: dict[str, Any] = {}
    elif isinstance(raw_body, dict):
        data = raw_body
    else:
        return None, None, None, None, _bad_request("Request body must be a JSON object")

    raw_und = data.get("underlying", "NIFTY")
    raw_exch = data.get("exchange", "NFO")
    if not isinstance(raw_und, str) or not isinstance(raw_exch, str):
        return None, None, None, None, _bad_request("underlying and exchange must be strings")

    underlying = raw_und.strip().upper()[:20]
    exchange = raw_exch.strip().upper()[:20]

    if not underlying or not _UNDERLYING_RE.match(underlying):
        return None, None, None, None, _bad_request("Invalid underlying")
    if exchange and not _EXCHANGE_RE.match(exchange):
        return None, None, None, None, _bad_request("Invalid exchange")

    return api_key, underlying, exchange, data, None


@oi_time_machine_bp.route("/oitimemachine/api/scan", methods=["POST"])
@cross_origin()
@check_session_validity
def api_scan() -> tuple[Response, int]:
    """Capture a live snapshot for the selected expiry and return its chart patch."""
    try:
        api_key, underlying, exchange, data, err = _auth_and_base_params()
        if err is not None:
            return err

        force_refresh, b_err = _read_bool(data, "force_refresh", False)
        if b_err:
            return _bad_request(b_err)

        raw_interval = data.get("interval", "3m")
        if not isinstance(raw_interval, str) or raw_interval.strip() not in ALLOWED_CHART_INTERVALS:
            return _bad_request("interval must be 1m, 3m, or 5m")

        target_expiry, exp_err = _read_expiry(data)
        if exp_err:
            return _bad_request(exp_err)

        _, resp, status_code = run_live_scan(
            underlying,
            exchange,
            api_key,
            force_refresh_universe=force_refresh,
            chart_interval=raw_interval.strip(),
            target_expiry=target_expiry,
        )
        return jsonify(resp), status_code
    except Exception as exc:
        logger.exception(f"Error in OI Time Machine scan API: {exc}")
        return jsonify({"status": "error", "message": "An error occurred processing your request"}), 500


@oi_time_machine_bp.route("/oitimemachine/api/snapshot", methods=["POST"])
@cross_origin()
@check_session_validity
def api_snapshot() -> tuple[Response, int]:
    """Return latest cached snapshot or reconstruct state as of an epoch timestamp."""
    try:
        api_key, underlying, exchange, data, err = _auth_and_base_params()
        if err is not None:
            return err

        as_of: int | None = None
        if "as_of" in data and data["as_of"] is not None:
            raw_as_of = data["as_of"]
            if isinstance(raw_as_of, bool) or not isinstance(raw_as_of, int):
                return _bad_request("as_of must be an integer epoch timestamp")
            as_of = raw_as_of

        target_expiry, exp_err = _read_expiry(data)
        if exp_err:
            return _bad_request(exp_err)

        _, resp, status_code = get_snapshot_view(
            underlying, exchange, api_key, as_of=as_of, target_expiry=target_expiry
        )
        return jsonify(resp), status_code
    except Exception as exc:
        logger.exception(f"Error in OI Time Machine snapshot API: {exc}")
        return jsonify({"status": "error", "message": "An error occurred processing your request"}), 500


@oi_time_machine_bp.route("/oitimemachine/api/timestamps", methods=["POST"])
@cross_origin()
@check_session_validity
def api_timestamps() -> tuple[Response, int]:
    """List recorded snapshot timestamps available for replay."""
    try:
        api_key, underlying, exchange, data, err = _auth_and_base_params()
        if err is not None:
            return err

        raw_date = data.get("trading_date")
        if raw_date is not None and not isinstance(raw_date, str):
            return _bad_request("trading_date must be a string")

        limit, l_err = _read_int(data, "limit", 300, minimum=1, maximum=1000)
        if l_err:
            return _bad_request(l_err)

        _, resp, status_code = get_timeline_timestamps(
            underlying, exchange, api_key, trading_date=raw_date, limit=limit
        )
        return jsonify(resp), status_code
    except Exception as exc:
        logger.exception(f"Error in OI Time Machine timestamps API: {exc}")
        return jsonify({"status": "error", "message": "An error occurred processing your request"}), 500


@oi_time_machine_bp.route("/oitimemachine/api/strike", methods=["POST"])
@cross_origin()
@check_session_validity
def api_strike() -> tuple[Response, int]:
    """Return past-to-current state machine details for one strike."""
    try:
        api_key, underlying, exchange, data, err = _auth_and_base_params()
        if err is not None:
            return err

        raw_strike = data.get("strike")
        if isinstance(raw_strike, bool) or not isinstance(raw_strike, (int, float)):
            return _bad_request("Valid numeric strike is required")

        target_expiry, exp_err = _read_expiry(data)
        if exp_err:
            return _bad_request(exp_err)

        _, resp, status_code = get_strike_state_view(
            underlying, exchange, float(raw_strike), api_key, expiry=target_expiry
        )
        return jsonify(resp), status_code
    except Exception as exc:
        logger.exception(f"Error in OI Time Machine strike API: {exc}")
        return jsonify({"status": "error", "message": "An error occurred processing your request"}), 500


@oi_time_machine_bp.route("/oitimemachine/api/backfill", methods=["POST"])
@cross_origin()
@check_session_validity
def api_backfill() -> tuple[Response, int]:
    """Sync historical option OI for the selected expiry into RAM and DuckDB."""
    try:
        api_key, underlying, exchange, data, err = _auth_and_base_params()
        if err is not None:
            return err

        days_back, d_err = _read_int(data, "days_back", 3, minimum=1, maximum=15)
        if d_err:
            return _bad_request(d_err)

        raw_interval = data.get("interval", "3m")
        if not isinstance(raw_interval, str) or raw_interval.strip() not in ALLOWED_BACKFILL_INTERVALS:
            return _bad_request("Unsupported backfill interval")

        top_strikes, ts_err = _read_int(data, "top_strikes", 18, minimum=2, maximum=30)
        if ts_err:
            return _bad_request(ts_err)

        current_expiry_only, c_err = _read_bool(data, "current_expiry_only", True)
        if c_err:
            return _bad_request(c_err)
        force_refresh, f_err = _read_bool(data, "force_refresh", False)
        if f_err:
            return _bad_request(f_err)
        oi_only, o_err = _read_bool(data, "oi_only", True)
        if o_err:
            return _bad_request(o_err)
        progressive, p_err = _read_bool(data, "progressive", True)
        if p_err:
            return _bad_request(p_err)

        strikes_filter: list[float] | None = None
        if "strikes" in data and data["strikes"] is not None:
            raw_strikes = data["strikes"]
            if not isinstance(raw_strikes, list):
                return _bad_request("strikes must be a list of numbers")
            if raw_strikes:
                parsed: list[float] = []
                for item in raw_strikes[:30]:
                    if isinstance(item, bool) or not isinstance(item, (int, float)):
                        return _bad_request("Invalid strikes filter")
                    parsed.append(float(item))
                strikes_filter = parsed

        target_expiry, exp_err = _read_expiry(data)
        if exp_err:
            return _bad_request(exp_err)

        _, resp, status_code = run_historical_backfill(
            underlying,
            exchange,
            api_key,
            days_back=days_back,
            interval=raw_interval.strip(),
            top_strikes=top_strikes,
            strikes_filter=strikes_filter,
            current_expiry_only=current_expiry_only,
            target_expiry=target_expiry,
            force_refresh=force_refresh,
            oi_only=oi_only,
            progressive=progressive,
        )
        return jsonify(resp), status_code
    except Exception as exc:
        logger.exception(f"Error in OI Time Machine backfill API: {exc}")
        return jsonify({"status": "error", "message": "An error occurred processing your request"}), 500


@oi_time_machine_bp.route("/oitimemachine/api/chart", methods=["POST"])
@cross_origin()
@check_session_validity
def api_chart() -> tuple[Response, int]:
    """Return Spot OHLC candles and selected-expiry strike OI from RAM and DuckDB."""
    try:
        api_key, underlying, exchange, data, err = _auth_and_base_params()
        if err is not None:
            return err

        raw_interval = data.get("interval", "3m")
        if not isinstance(raw_interval, str) or raw_interval.strip() not in ALLOWED_CHART_INTERVALS:
            return _bad_request("Chart interval must be 1m, 3m, or 5m")

        raw_tier = data.get("expiry_tier", "CURRENT")
        if not isinstance(raw_tier, str) or raw_tier.strip().upper() not in ALLOWED_EXPIRY_TIERS:
            return _bad_request("Invalid expiry_tier")

        target_expiry, exp_err = _read_expiry(data)
        if exp_err:
            return _bad_request(exp_err)

        raw_action = data.get("action", "ensure_live")
        if not isinstance(raw_action, str) or raw_action.strip() not in ALLOWED_CHART_ACTIONS:
            return _bad_request("Invalid chart action")

        before_ts: int | None = None
        if "before_ts" in data and data["before_ts"] is not None:
            raw_before = data["before_ts"]
            if isinstance(raw_before, bool) or not isinstance(raw_before, int):
                return _bad_request("before_ts must be an integer epoch timestamp")
            before_ts = raw_before

        bars_limit, bl_err = _read_int(data, "bars_limit", 800, minimum=20, maximum=1500)
        if bl_err:
            return _bad_request(bl_err)

        refresh_spot, rs_err = _read_bool(data, "refresh_spot", False)
        if rs_err:
            return _bad_request(rs_err)

        _, resp, status_code = get_chart_view(
            underlying,
            exchange,
            api_key,
            interval=raw_interval.strip(),
            expiry_tier=raw_tier.strip().upper(),
            target_expiry=target_expiry,
            action=raw_action.strip(),
            before_ts=before_ts,
            bars_limit=bars_limit,
            refresh_spot=refresh_spot,
        )
        return jsonify(resp), status_code
    except Exception as exc:
        logger.exception(f"Error in OI Time Machine chart API: {exc}")
        return jsonify({"status": "error", "message": "An error occurred processing your request"}), 500
