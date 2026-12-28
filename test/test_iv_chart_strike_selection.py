"""Tests for optional strike selection in IV Chart service and blueprint."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from flask import Flask
import opengreeks.black76 as b76
import pytest

import blueprints.ivchart as ivchart_bp_module
import services.iv_chart_service as chart_service

IST = ZoneInfo("Asia/Kolkata")


def _make_candles(start: datetime, count: int, price: float, volume: int = 1000) -> list[dict]:
    return [
        {
            "timestamp": int((start + timedelta(minutes=5 * idx)).timestamp()),
            "open": price,
            "high": price,
            "low": price,
            "close": price,
            "volume": volume,
            "oi": 0,
        }
        for idx in range(count)
    ]


def _setup_market(monkeypatch: pytest.MonkeyPatch, strikes: list[float], ltp: float = 25010.0):
    start = datetime(2026, 12, 23, 9, 15, tzinfo=IST)
    asked: list[str] = []
    history = {
        "NIFTY": _make_candles(start, 4, ltp, volume=0),
        "NIFTY30DEC2625000CE": _make_candles(start, 4, 210.0),
        "NIFTY30DEC2625000PE": _make_candles(start, 4, 180.0),
        "NIFTY30DEC2625200CE": _make_candles(start, 4, 120.0),
        "NIFTY30DEC2625200PE": _make_candles(start, 4, 290.0),
    }

    def fake_history(symbol: str, **_: object):
        asked.append(symbol)
        return True, {"status": "success", "data": history.get(symbol, [])}, 200

    monkeypatch.setattr(
        chart_service, "get_quotes", lambda **_: (True, {"data": {"ltp": ltp}}, 200)
    )
    monkeypatch.setattr(chart_service, "get_available_strikes", lambda *_: strikes)
    monkeypatch.setattr(chart_service, "get_history", fake_history)
    return asked


def test_default_strike_uses_atm_and_returns_sorted_strikes(monkeypatch: pytest.MonkeyPatch):
    asked = _setup_market(monkeypatch, [25200.0, 24800.0, 25000.0], ltp=25010.0)

    ok, resp, status = chart_service.get_iv_chart_data(
        underlying="NIFTY",
        exchange="NSE_INDEX",
        expiry_date="30DEC26",
        interval="5m",
        api_key="test-key",
    )

    assert (ok, status) == (True, 200), resp
    data = resp["data"]
    assert data["atm_strike"] == 25000.0
    assert data["selected_strike"] == 25000.0
    assert data["forward_mode"] == "parity"
    assert data["strikes"] == [24800.0, 25000.0, 25200.0]
    assert data["ce_symbol"] == "NIFTY30DEC2625000CE"
    assert data["pe_symbol"] == "NIFTY30DEC2625000PE"
    assert asked == ["NIFTY", "NIFTY30DEC2625000CE", "NIFTY30DEC2625000PE"]


def test_explicit_non_atm_strike_fetches_selected_legs_and_preserves_atm(
    monkeypatch: pytest.MonkeyPatch,
):
    asked = _setup_market(monkeypatch, [24800.0, 25000.0, 25200.0], ltp=25010.0)

    ok, resp, status = chart_service.get_iv_chart_data(
        underlying="NIFTY",
        exchange="NSE_INDEX",
        expiry_date="30DEC26",
        interval="5m",
        api_key="test-key",
        strike=25200,
    )

    assert (ok, status) == (True, 200), resp
    data = resp["data"]
    assert data["atm_strike"] == 25000.0
    assert data["selected_strike"] == 25200.0
    assert data["forward_mode"] == "parity"
    assert data["ce_symbol"] == "NIFTY30DEC2625200CE"
    assert data["pe_symbol"] == "NIFTY30DEC2625200PE"
    assert [entry["strike"] for entry in data["series"]] == [25200, 25200]
    assert asked == [
        "NIFTY",
        "NIFTY30DEC2625200CE",
        "NIFTY30DEC2625200PE",
        "NIFTY30DEC2625000CE",
        "NIFTY30DEC2625000PE",
    ]


def test_non_atm_parity_uses_atm_forward_not_wing_pair(monkeypatch: pytest.MonkeyPatch):
    start = datetime(2026, 12, 23, 9, 15, tzinfo=IST)
    expiry = datetime(2026, 12, 30, 15, 30)
    spot = 25000.0
    true_fwd = 25060.0
    times = [start + timedelta(minutes=5 * idx) for idx in range(4)]

    def series(prices: list[float], volume: int = 1000) -> list[dict]:
        return [
            {
                "timestamp": int(ts.timestamp()),
                "open": px,
                "high": px,
                "low": px,
                "close": px,
                "volume": volume,
                "oi": 0,
            }
            for ts, px in zip(times, prices, strict=True)
        ]

    years = [(expiry - ts.replace(tzinfo=None)).total_seconds() / (365 * 86400) for ts in times]
    history = {
        "NIFTY": series([spot] * 4, volume=0),
        "NIFTY30DEC2625000CE": series([b76.black("c", true_fwd, 25000.0, t, 0.0, 0.15) for t in years]),
        "NIFTY30DEC2625000PE": series([b76.black("p", true_fwd, 25000.0, t, 0.0, 0.15) for t in years]),
        # Wing legs carry distinct IVs (CE 14%, PE 18%) off the true ATM forward 25060.
        "NIFTY30DEC2625200CE": series([b76.black("c", true_fwd, 25200.0, t, 0.0, 0.14) for t in years]),
        "NIFTY30DEC2625200PE": series([b76.black("p", true_fwd, 25200.0, t, 0.0, 0.18) for t in years]),
    }
    asked: list[str] = []

    def fake_history(symbol: str, **_: object):
        asked.append(symbol)
        return True, {"status": "success", "data": history[symbol]}, 200

    monkeypatch.setattr(chart_service, "get_quotes", lambda **_: (True, {"data": {"ltp": spot}}, 200))
    monkeypatch.setattr(chart_service, "get_available_strikes", lambda *_: [25000.0, 25200.0])
    monkeypatch.setattr(chart_service, "get_history", fake_history)

    ok, resp, status = chart_service.get_iv_chart_data(
        underlying="NIFTY",
        exchange="NSE_INDEX",
        expiry_date="30DEC26",
        interval="5m",
        api_key="test-key",
        strike=25200,
        forward_mode="parity",
    )

    assert (ok, status) == (True, 200), resp
    by_type = {entry["option_type"]: entry["iv_data"] for entry in resp["data"]["series"]}
    for pt in by_type["CE"]:
        assert pt["forward_source"] == "atm_pair"
        assert pt["forward_price"] == pytest.approx(true_fwd, abs=0.01)
        assert pt["iv"] == pytest.approx(14.0, abs=0.02)
    for pt in by_type["PE"]:
        assert pt["forward_source"] == "atm_pair"
        assert pt["forward_price"] == pytest.approx(true_fwd, abs=0.01)
        assert pt["iv"] == pytest.approx(18.0, abs=0.02)


def test_non_atm_parity_falls_back_to_underlying_when_atm_history_missing(
    monkeypatch: pytest.MonkeyPatch,
):
    start = datetime(2026, 12, 23, 9, 15, tzinfo=IST)
    history = {
        "NIFTY": _make_candles(start, 4, 25010.0, volume=0),
        "NIFTY30DEC2625200CE": _make_candles(start, 4, 120.0),
        "NIFTY30DEC2625200PE": _make_candles(start, 4, 290.0),
    }

    def fake_history(symbol: str, **_: object):
        if symbol not in history:
            return False, {"status": "error", "message": "No data"}, 400
        return True, {"status": "success", "data": history[symbol]}, 200

    monkeypatch.setattr(
        chart_service, "get_quotes", lambda **_: (True, {"data": {"ltp": 25010.0}}, 200)
    )
    monkeypatch.setattr(chart_service, "get_available_strikes", lambda *_: [25000.0, 25200.0])
    monkeypatch.setattr(chart_service, "get_history", fake_history)

    ok, resp, status = chart_service.get_iv_chart_data(
        underlying="NIFTY",
        exchange="NSE_INDEX",
        expiry_date="30DEC26",
        interval="5m",
        api_key="test-key",
        strike=25200,
        forward_mode="parity",
    )

    assert (ok, status) == (True, 200), resp
    for entry in resp["data"]["series"]:
        for pt in entry["iv_data"]:
            assert pt["forward_source"] == "underlying"
            assert pt["forward_price"] == 25010.0


def test_underlying_mode_skips_atm_fetch_and_uses_spot(monkeypatch: pytest.MonkeyPatch):
    asked = _setup_market(monkeypatch, [24800.0, 25000.0, 25200.0], ltp=25010.0)

    ok, resp, status = chart_service.get_iv_chart_data(
        underlying="NIFTY",
        exchange="NSE_INDEX",
        expiry_date="30DEC26",
        interval="5m",
        api_key="test-key",
        strike=25200,
        forward_mode="underlying",
    )

    assert (ok, status) == (True, 200), resp
    assert resp["data"]["forward_mode"] == "underlying"
    assert asked == ["NIFTY", "NIFTY30DEC2625200CE", "NIFTY30DEC2625200PE"]
    for entry in resp["data"]["series"]:
        for pt in entry["iv_data"]:
            assert pt["forward_source"] == "underlying"
            assert pt["forward_price"] == 25010.0


@pytest.mark.parametrize("bad_mode", ["futures", "spot", 123, True])
def test_service_rejects_invalid_forward_mode_with_400(monkeypatch: pytest.MonkeyPatch, bad_mode):
    _setup_market(monkeypatch, [25000.0], ltp=25010.0)

    ok, resp, status = chart_service.get_iv_chart_data(
        underlying="NIFTY",
        exchange="NSE_INDEX",
        expiry_date="30DEC26",
        interval="5m",
        api_key="test-key",
        forward_mode=bad_mode,
    )

    assert (ok, status) == (False, 400)
    assert resp["status"] == "error"


def test_unavailable_strike_returns_400(monkeypatch: pytest.MonkeyPatch):
    _setup_market(monkeypatch, [24800.0, 25000.0, 25200.0], ltp=25010.0)

    ok, resp, status = chart_service.get_iv_chart_data(
        underlying="NIFTY",
        exchange="NSE_INDEX",
        expiry_date="30DEC26",
        interval="5m",
        api_key="test-key",
        strike=25150,
    )

    assert (ok, status) == (False, 400)
    assert resp["status"] == "error"
    assert "25150" in resp["message"]


def test_get_default_symbols_supports_optional_strike(monkeypatch: pytest.MonkeyPatch):
    _setup_market(monkeypatch, [25200.0, 25000.0, 24800.0], ltp=25010.0)

    ok, resp, status = chart_service.get_default_symbols(
        underlying="NIFTY",
        exchange="NSE_INDEX",
        expiry_date="30DEC26",
        api_key="test-key",
        strike=25200.0,
    )

    assert (ok, status) == (True, 200), resp
    data = resp["data"]
    assert data["atm_strike"] == 25000.0
    assert data["selected_strike"] == 25200.0
    assert data["strikes"] == [24800.0, 25000.0, 25200.0]
    assert data["ce_symbol"] == "NIFTY30DEC2625200CE"
    assert data["pe_symbol"] == "NIFTY30DEC2625200PE"


@pytest.fixture
def ivchart_client(monkeypatch: pytest.MonkeyPatch):
    app = Flask(__name__)
    app.secret_key = "test-secret"
    app.register_blueprint(ivchart_bp_module.ivchart_bp)

    monkeypatch.setattr("utils.session.is_session_valid", lambda: True)
    monkeypatch.setattr(ivchart_bp_module, "get_auth_token", lambda _: "token")
    monkeypatch.setattr(ivchart_bp_module, "get_api_key_for_tradingview", lambda _: "api-key")

    client = app.test_client()
    with client.session_transaction() as sess:
        sess["user"] = "tester"
        sess["broker"] = "angel"
        sess["logged_in"] = True
    return client


@pytest.mark.parametrize("bad_strike", [True, False, "25200", "abc", -100, 0, []])
def test_iv_data_rejects_invalid_strike_with_400(
    ivchart_client, monkeypatch: pytest.MonkeyPatch, bad_strike
):
    called = False

    def fail_if_called(**_):
        nonlocal called
        called = True
        return True, {"status": "success"}, 200

    monkeypatch.setattr(ivchart_bp_module, "get_iv_chart_data", fail_if_called)

    resp = ivchart_client.post(
        "/ivchart/api/iv-data",
        json={
            "underlying": "NIFTY",
            "exchange": "NSE_INDEX",
            "expiry_date": "30DEC26",
            "interval": "5m",
            "strike": bad_strike,
        },
    )

    assert resp.status_code == 400
    assert resp.get_json()["status"] == "error"
    assert called is False


def test_iv_data_and_default_symbols_forward_valid_strike(
    ivchart_client, monkeypatch: pytest.MonkeyPatch
):
    calls: dict[str, dict] = {}

    def fake_iv_data(**kwargs):
        calls["iv_data"] = kwargs
        return True, {"status": "success", "data": {}}, 200

    def fake_default_symbols(**kwargs):
        calls["default_symbols"] = kwargs
        return True, {"status": "success", "data": {}}, 200

    monkeypatch.setattr(ivchart_bp_module, "get_iv_chart_data", fake_iv_data)
    monkeypatch.setattr(ivchart_bp_module, "get_default_symbols", fake_default_symbols)

    r1 = ivchart_client.post(
        "/ivchart/api/iv-data",
        json={
            "underlying": "NIFTY",
            "exchange": "NSE_INDEX",
            "expiry_date": "30DEC26",
            "interval": "5m",
            "strike": 25200,
        },
    )
    r2 = ivchart_client.post(
        "/ivchart/api/default-symbols",
        json={
            "underlying": "NIFTY",
            "exchange": "NSE_INDEX",
            "expiry_date": "30DEC26",
            "strike": 25200.0,
        },
    )

    assert r1.status_code == 200
    assert r2.status_code == 200
    assert calls["iv_data"]["strike"] == 25200.0
    assert calls["default_symbols"]["strike"] == 25200.0


def test_default_symbols_rejects_invalid_strike_with_400(ivchart_client):
    resp = ivchart_client.post(
        "/ivchart/api/default-symbols",
        json={
            "underlying": "NIFTY",
            "exchange": "NSE_INDEX",
            "expiry_date": "30DEC26",
            "strike": "bad",
        },
    )

    assert resp.status_code == 400
    assert resp.get_json()["status"] == "error"


@pytest.mark.parametrize("bad_mode", ["futures", "spot", 123, True, []])
def test_iv_data_rejects_invalid_forward_mode_with_400(
    ivchart_client, monkeypatch: pytest.MonkeyPatch, bad_mode
):
    called = False

    def fail_if_called(**_):
        nonlocal called
        called = True
        return True, {"status": "success"}, 200

    monkeypatch.setattr(ivchart_bp_module, "get_iv_chart_data", fail_if_called)

    resp = ivchart_client.post(
        "/ivchart/api/iv-data",
        json={
            "underlying": "NIFTY",
            "exchange": "NSE_INDEX",
            "expiry_date": "30DEC26",
            "interval": "5m",
            "forward_mode": bad_mode,
        },
    )

    assert resp.status_code == 400
    assert resp.get_json()["status"] == "error"
    assert called is False


def test_iv_data_forwards_normalized_forward_mode(ivchart_client, monkeypatch: pytest.MonkeyPatch):
    captured: list[str] = []

    def fake_iv_data(**kwargs):
        captured.append(kwargs["forward_mode"])
        return True, {"status": "success", "data": {}}, 200

    monkeypatch.setattr(ivchart_bp_module, "get_iv_chart_data", fake_iv_data)

    r1 = ivchart_client.post(
        "/ivchart/api/iv-data",
        json={
            "underlying": "NIFTY",
            "exchange": "NSE_INDEX",
            "expiry_date": "30DEC26",
            "interval": "5m",
            "forward_mode": "underlying",
        },
    )
    r2 = ivchart_client.post(
        "/ivchart/api/iv-data",
        json={
            "underlying": "NIFTY",
            "exchange": "NSE_INDEX",
            "expiry_date": "30DEC26",
            "interval": "5m",
            "forward_mode": " PARITY ",
        },
    )

    assert r1.status_code == 200
    assert r2.status_code == 200
    assert captured == ["underlying", "parity"]
