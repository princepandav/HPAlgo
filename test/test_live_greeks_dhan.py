"""Phase 4 tests for Dhan live Option Greeks `/v2/optionchain` adapter."""

from __future__ import annotations

import json

import pytest

import broker.dhan.api.data as dhan_data
from services.live_greeks.models import SOURCE_BROKER_LIVE
from services.live_greeks.validator import validate_greek_rows


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("29DEC26", "2026-12-29"),
        ("31-dec-26", "2026-12-31"),
        ("07JAN2027", "2027-01-07"),
        ("2027-01-14", "2027-01-14"),
    ],
)
def test_to_dhan_expiry_date(raw: str, expected: str):
    assert dhan_data._to_dhan_expiry_date(raw) == expected


@pytest.mark.parametrize(
    ("underlying", "options_ex", "token_map", "expected_scrip"),
    [
        ("NIFTY", "NFO", {("NIFTY", "NSE_INDEX"): "13"}, 13),
        ("SENSEX", "BFO", {("SENSEX", "BSE_INDEX"): "51"}, 51),
    ],
)
def test_dhan_get_live_option_greeks_nifty_and_sensex(
    monkeypatch: pytest.MonkeyPatch,
    underlying: str,
    options_ex: str,
    token_map: dict,
    expected_scrip: int,
):
    captured: dict = {}
    monkeypatch.setattr(dhan_data, "get_token", lambda sym, ex: token_map.get((sym, ex)))

    def fake_api(endpoint, auth, method, payload, retry_count=0):
        captured["endpoint"] = endpoint
        captured["method"] = method
        captured["payload"] = json.loads(payload)
        return {
            "status": "success",
            "data": {
                "last_price": 25010.0,
                "oc": {
                    "25000.000000": {
                        "ce": {
                            "implied_volatility": 14.5,
                            "volume": 85000,
                            "greeks": {
                                "delta": 0.52,
                                "gamma": 0.0009,
                                "theta": -15.2,
                                "vega": 12.1,
                            },
                        },
                        "pe": {
                            "implied_volatility": 0.0,  # Illiquid -> validator nulls IV.
                            "volume": 0,
                            "greeks": {
                                "delta": -0.48,
                                "gamma": 0.0009,
                                "theta": -14.8,
                                "vega": 12.1,
                            },
                        },
                    }
                },
            },
        }

    monkeypatch.setattr(dhan_data, "get_api_response", fake_api)
    handler = dhan_data.BrokerData("tok")
    res = handler.get_live_option_greeks(underlying, options_ex, "31DEC26")

    assert captured["endpoint"] == "/v2/optionchain"
    assert captured["method"] == "POST"
    assert captured["payload"] == {
        "UnderlyingScrip": expected_scrip,
        "UnderlyingSeg": "IDX_I",
        "Expiry": "2026-12-31",
    }
    assert res["status"] == "ok"
    assert len(res["rows"]) == 2

    valid, rejected, _ = validate_greek_rows(
        res["rows"],
        underlying=underlying,
        exchange=options_ex,
        expiry="31DEC26",
        broker="dhan",
        trading_date="2026-12-28",
        bucket_ts=1_766_900_100,
        fetched_at=1_766_900_102,
    )
    assert len(valid) == 2
    assert rejected == 0
    assert all(r["broker"] == "dhan" and r["source"] == SOURCE_BROKER_LIVE for r in valid)
    ce, pe = valid
    assert ce["iv"] == 14.5
    assert pe["iv"] is None


def test_dhan_greeks_missing_token_returns_unsupported(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(dhan_data, "get_token", lambda *a: None)
    handler = dhan_data.BrokerData("tok")
    res = handler.get_live_option_greeks("SENSEX", "BFO", "31DEC26")
    assert res["status"] == "unsupported"
    assert res["code"] == "MISSING_UNDERLYING_TOKEN"


def test_dhan_greeks_rate_limit_classified(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(dhan_data, "get_token", lambda sym, ex: "51")

    def fake_api(*a, **k):
        raise Exception("Rate limit exceeded. Please wait before making more requests.")

    monkeypatch.setattr(dhan_data, "get_api_response", fake_api)
    handler = dhan_data.BrokerData("tok")
    res = handler.get_live_option_greeks("SENSEX", "BFO", "31DEC26")
    assert res["status"] == "rate_limited"
    assert res["code"] == "805"


def test_dhan_greeks_rate_limit_bucket_isolated(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(dhan_data, "DHAN_GREEKS_INTERVAL", 3.5)
    monkeypatch.setattr(dhan_data, "DHAN_DATA_INTERVAL", 0.0)
    monkeypatch.setattr(dhan_data, "_last_api_call_time", {"data": 0.0, "quote": 0.0, "greeks": 0.0})
    slept: list[float] = []
    monkeypatch.setattr(dhan_data.time, "sleep", lambda sec: slept.append(sec))

    dhan_data._apply_rate_limit("greeks")
    dhan_data._apply_rate_limit("data")
    dhan_data._apply_rate_limit("greeks")

    assert len(slept) == 1
    assert 3.0 <= slept[0] <= 3.6
