"""Live Broker Option Greeks Blueprint.

Serves recorded broker-native live Option Greeks snapshots and intraday history
from L1 RAM and `db/live_greeks.db` (zero broker calls per HTTP request).
"""

from __future__ import annotations

import math
from datetime import datetime

from flask import Blueprint, jsonify, request
from flask_cors import cross_origin

from services.live_greeks import service as live_greeks_service
from utils.constants import VALID_EXCHANGES
from utils.logging import get_logger
from utils.session import check_session_validity

logger = get_logger(__name__)

live_greeks_bp = Blueprint("live_greeks_bp", __name__, url_prefix="/")


def _bad_request(message: str):
    return jsonify({"status": "error", "message": message}), 400


def _read_json_dict():
    payload = request.get_json(silent=True)
    if payload is None:
        return {}, None
    if not isinstance(payload, dict):
        return None, "Request body must be a JSON object"
    return payload, None


def _parse_underlying_exchange(data: dict):
    underlying = data.get("underlying")
    exchange = data.get("exchange")
    if not isinstance(underlying, str) or not underlying.strip():
        return None, None, "underlying is required"
    if not isinstance(exchange, str) or not exchange.strip():
        return None, None, "exchange is required"
    ex = exchange.strip().upper()
    if ex not in VALID_EXCHANGES:
        return None, None, f"Invalid exchange '{ex}'"
    return underlying.strip().upper(), ex, None


def _parse_expiry(data: dict):
    raw = data.get("expiry")
    if not isinstance(raw, str) or not raw.strip():
        return None, "expiry is required"
    cleaned = raw.strip().replace("-", "").upper()
    for fmt in ("%d%b%y", "%d%b%Y"):
        try:
            dt = datetime.strptime(cleaned, fmt)
            return dt.strftime("%d%b%y").upper(), None
        except ValueError:
            continue
    return None, "expiry must be a valid DDMMMYY or DD-MMM-YY date"


def _parse_positive_strike(data: dict):
    raw = data.get("strike")
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None, "strike must be a positive finite number"
    val = float(raw)
    if not math.isfinite(val) or val <= 0:
        return None, "strike must be a positive finite number"
    return val, None


def _parse_days(data: dict):
    raw = data.get("days", 1)
    if isinstance(raw, bool) or not isinstance(raw, int):
        return None, "days must be an integer between 1 and 30"
    if not (1 <= raw <= 30):
        return None, "days must be between 1 and 30"
    return raw, None


@live_greeks_bp.route("/live-greeks/api/status", methods=["GET"])
@cross_origin()
@check_session_validity
def api_status():
    """Return Live Broker Option Greeks collector state and per-slot health."""
    try:
        return jsonify({"status": "success", "data": live_greeks_service.get_status()}), 200
    except Exception as exc:
        logger.exception(f"Error in live-greeks status API: {exc}")
        return jsonify({"status": "error", "message": str(exc)}), 500


@live_greeks_bp.route("/live-greeks/api/expiries", methods=["POST"])
@cross_origin()
@check_session_validity
def api_expiries():
    """Return resolved active slots plus recorded SQLite expiries and coverage."""
    try:
        data, body_err = _read_json_dict()
        if body_err:
            return _bad_request(body_err)
        underlying, exchange, err = _parse_underlying_exchange(data)
        if err:
            return _bad_request(err)
        result = live_greeks_service.get_expiries(underlying, exchange)
        return jsonify({"status": "success", "data": result}), 200
    except Exception as exc:
        logger.exception(f"Error in live-greeks expiries API: {exc}")
        return jsonify({"status": "error", "message": str(exc)}), 500


@live_greeks_bp.route("/live-greeks/api/snapshot", methods=["POST"])
@cross_origin()
@check_session_validity
def api_snapshot():
    """Return latest recorded full-chain broker Greek snapshot for an expiry."""
    try:
        data, body_err = _read_json_dict()
        if body_err:
            return _bad_request(body_err)
        underlying, exchange, err = _parse_underlying_exchange(data)
        if err:
            return _bad_request(err)
        expiry, exp_err = _parse_expiry(data)
        if exp_err:
            return _bad_request(exp_err)
        result = live_greeks_service.get_snapshot(underlying, exchange, expiry)
        return jsonify({"status": "success", "data": result}), 200
    except Exception as exc:
        logger.exception(f"Error in live-greeks snapshot API: {exc}")
        return jsonify({"status": "error", "message": str(exc)}), 500


@live_greeks_bp.route("/live-greeks/api/series", methods=["POST"])
@cross_origin()
@check_session_validity
def api_series():
    """Return recorded CE/PE Greek time series for one strike across `days` sessions."""
    try:
        data, body_err = _read_json_dict()
        if body_err:
            return _bad_request(body_err)
        underlying, exchange, err = _parse_underlying_exchange(data)
        if err:
            return _bad_request(err)
        expiry, exp_err = _parse_expiry(data)
        if exp_err:
            return _bad_request(exp_err)
        strike, strike_err = _parse_positive_strike(data)
        if strike_err:
            return _bad_request(strike_err)
        days, days_err = _parse_days(data)
        if days_err:
            return _bad_request(days_err)
        result = live_greeks_service.get_series(
            underlying, exchange, expiry, strike, days=days
        )
        return jsonify({"status": "success", "data": result}), 200
    except Exception as exc:
        logger.exception(f"Error in live-greeks series API: {exc}")
        return jsonify({"status": "error", "message": str(exc)}), 500
