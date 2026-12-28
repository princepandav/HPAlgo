"""
IV Chart Blueprint
Serves intraday Implied Volatility chart data for ATM options.
"""

import math

from flask import Blueprint, jsonify, request, session
from flask_cors import cross_origin

from database.auth_db import get_api_key_for_tradingview, get_auth_token
from services.intervals_service import get_intervals
from services.iv_chart_service import (
    FORWARD_MODE_PARITY,
    VALID_FORWARD_MODES,
    get_default_symbols,
    get_iv_chart_data,
)
from utils.logging import get_logger
from utils.session import check_session_validity

logger = get_logger(__name__)

ivchart_bp = Blueprint("ivchart_bp", __name__, url_prefix="/")


def _parse_optional_strike(data):
    """Parse optional strike from request JSON; returns (strike_or_none, error_or_none)."""
    if "strike" not in data or data["strike"] is None or data["strike"] == "":
        return None, None
    raw = data["strike"]
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None, "strike must be a positive finite number"
    strike = float(raw)
    if not math.isfinite(strike) or strike <= 0:
        return None, "strike must be a positive finite number"
    return strike, None


def _parse_forward_mode(data):
    """Parse optional forward_mode from request JSON; refuses unknown values."""
    if "forward_mode" not in data or data["forward_mode"] is None or data["forward_mode"] == "":
        return FORWARD_MODE_PARITY, None
    raw = data["forward_mode"]
    if not isinstance(raw, str):
        return None, "forward_mode must be 'parity' or 'underlying'"
    mode = raw.strip().lower()
    if mode not in VALID_FORWARD_MODES:
        return None, "forward_mode must be 'parity' or 'underlying'"
    return mode, None


@ivchart_bp.route("/ivchart/api/iv-data", methods=["POST"])
@cross_origin()
@check_session_validity
def iv_data():
    """Get intraday IV time series for ATM CE and PE options."""
    try:
        broker = session.get("broker")
        if not broker:
            return jsonify({"status": "error", "message": "Broker not set in session"}), 400

        login_username = session["user"]
        auth_token = get_auth_token(login_username)
        if auth_token is None:
            return jsonify({"status": "error", "message": "Authentication required"}), 401

        api_key = get_api_key_for_tradingview(login_username)
        if not api_key:
            return jsonify(
                {"status": "error", "message": "API key not configured. Please generate an API key in /apikey"}
            ), 401

        data = request.get_json(silent=True) or {}
        underlying = data.get("underlying", "").strip()
        exchange = data.get("exchange", "").strip()
        expiry_date = data.get("expiry_date", "").strip()
        interval = data.get("interval", "5m").strip()
        days = int(data.get("days", 1))
        strike, strike_err = _parse_optional_strike(data)
        forward_mode, mode_err = _parse_forward_mode(data)

        if not underlying or not exchange or not expiry_date:
            return jsonify(
                {"status": "error", "message": "underlying, exchange, and expiry_date are required"}
            ), 400

        if strike_err:
            return jsonify({"status": "error", "message": strike_err}), 400

        if mode_err:
            return jsonify({"status": "error", "message": mode_err}), 400

        success, response, status_code = get_iv_chart_data(
            underlying=underlying,
            exchange=exchange,
            expiry_date=expiry_date,
            interval=interval,
            api_key=api_key,
            days=days,
            strike=strike,
            forward_mode=forward_mode,
        )

        return jsonify(response), status_code

    except Exception as e:
        logger.exception(f"Error in IV chart API: {e}")
        return jsonify({"status": "error", "message": str(e)}), 500


@ivchart_bp.route("/ivchart/api/default-symbols", methods=["POST"])
@cross_origin()
@check_session_validity
def default_symbols():
    """Get ATM CE and PE symbol names for the given underlying and expiry."""
    try:
        login_username = session.get("user")
        if not login_username:
            return jsonify({"status": "error", "message": "Authentication required"}), 401

        api_key = get_api_key_for_tradingview(login_username)
        if not api_key:
            return jsonify(
                {"status": "error", "message": "API key not configured. Please generate an API key in /apikey"}
            ), 401

        data = request.get_json(silent=True) or {}
        underlying = data.get("underlying", "").strip()
        exchange = data.get("exchange", "").strip()
        expiry_date = data.get("expiry_date", "").strip()
        strike, strike_err = _parse_optional_strike(data)

        if not underlying or not exchange or not expiry_date:
            return jsonify(
                {"status": "error", "message": "underlying, exchange, and expiry_date are required"}
            ), 400

        if strike_err:
            return jsonify({"status": "error", "message": strike_err}), 400

        success, response, status_code = get_default_symbols(
            underlying=underlying,
            exchange=exchange,
            expiry_date=expiry_date,
            api_key=api_key,
            strike=strike,
        )

        return jsonify(response), status_code

    except Exception as e:
        logger.exception(f"Error in default symbols API: {e}")
        return jsonify({"status": "error", "message": str(e)}), 500


@ivchart_bp.route("/ivchart/api/intervals", methods=["GET"])
@cross_origin()
@check_session_validity
def intervals():
    """Get broker-supported intraday intervals."""
    try:
        login_username = session.get("user")
        if not login_username:
            return jsonify({"status": "error", "message": "Authentication required"}), 401

        api_key = get_api_key_for_tradingview(login_username)
        if not api_key:
            return jsonify(
                {"status": "error", "message": "API key not configured. Please generate an API key in /apikey"}
            ), 401

        success, response, status_code = get_intervals(api_key=api_key)

        if success:
            # Filter to intraday intervals only
            data = response.get("data", {})
            intraday = {
                "seconds": data.get("seconds", []),
                "minutes": data.get("minutes", []),
                "hours": data.get("hours", []),
            }
            return jsonify({"status": "success", "data": intraday}), 200

        return jsonify(response), status_code

    except Exception as e:
        logger.exception(f"Error fetching intervals: {e}")
        return jsonify({"status": "error", "message": str(e)}), 500
