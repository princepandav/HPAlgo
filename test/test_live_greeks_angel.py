"""Phase 1 tests for Angel One live Option Greeks adapter, models, and validator."""

from __future__ import annotations

import pytest

import broker.angel.api.data as angel_data
from services.live_greeks.models import SOURCE_BROKER_LIVE, parse_targets
from services.live_greeks.validator import validate_greek_rows


def test_parse_targets_deduplicates_and_validates():
    targets = parse_targets("nifty:nfo, SENSEX:BFO, NIFTY:NFO")
    assert [(t.underlying, t.exchange) for t in targets] == [
        ("NIFTY", "NFO"),
        ("SENSEX", "BFO"),
    ]
    with pytest.raises(ValueError):
        parse_targets("NIFTY")
    with pytest.raises(ValueError):
        parse_targets("   ")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("30DEC26", "30DEC2026"),
        ("30-dec-26", "30DEC2026"),
        ("06JAN2027", "06JAN2027"),
    ],
)
def test_to_angel_expiry_date(raw: str, expected: str):
    assert angel_data._to_angel_expiry_date(raw) == expected


def test_to_angel_expiry_date_rejects_invalid():
    with pytest.raises(ValueError):
        angel_data._to_angel_expiry_date("2026-12-30")


def test_angel_get_live_option_greeks_parses_chain(monkeypatch: pytest.MonkeyPatch):
    captured: dict = {}

    def fake_api(endpoint, auth, method, payload, max_retries=2):
        captured["endpoint"] = endpoint
        captured["method"] = method
        captured["payload"] = payload
        captured["max_retries"] = max_retries
        return {
            "status": True,
            "message": "SUCCESS",
            "errorcode": "",
            "data": [
                {
                    "name": "NIFTY",
                    "expiry": "30DEC2026",
                    "strikePrice": "25000.000000",
                    "optionType": "CE",
                    "delta": "0.512300",
                    "gamma": "0.000810",
                    "theta": "-14.220000",
                    "vega": "12.450000",
                    "impliedVolatility": "15.330000",
                    "tradeVolume": "24048.00",
                }
            ],
        }

    monkeypatch.setattr(angel_data, "get_api_response", fake_api)
    handler = angel_data.BrokerData("tok")
    result = handler.get_live_option_greeks("NIFTY", "NFO", "30DEC26")

    assert captured["endpoint"] == "/rest/secure/angelbroking/marketData/v1/optionGreek"
    assert captured["method"] == "POST"
    assert captured["payload"] == {"name": "NIFTY", "expirydate": "30DEC2026"}
    assert captured["max_retries"] == 1
    assert result["status"] == "ok"
    assert result["rows"][0]["strike"] == "25000.000000"
    assert result["rows"][0]["option_type"] == "CE"
    assert result["rows"][0]["iv"] == "15.330000"
    assert result["rows"][0]["trade_volume"] == "24048.00"


def test_angel_get_live_option_greeks_classifies_ab9019_as_unsupported(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(
        angel_data,
        "get_api_response",
        lambda *a, **k: {
            "status": False,
            "message": "No Data Available",
            "errorcode": "AB9019",
            "data": None,
        },
    )
    handler = angel_data.BrokerData("tok")
    result = handler.get_live_option_greeks("SENSEX", "BFO", "01JAN27")

    assert result["status"] == "unsupported"
    assert result["code"] == "AB9019"
    assert result["rows"] == []


def test_angel_get_live_option_greeks_classifies_rate_limit(monkeypatch: pytest.MonkeyPatch):
    def fake_api(*a, **k):
        raise Exception("Angel API rate limit exceeded. Please retry shortly.")

    monkeypatch.setattr(angel_data, "get_api_response", fake_api)
    handler = angel_data.BrokerData("tok")
    result = handler.get_live_option_greeks("NIFTY", "NFO", "30DEC26")

    assert result["status"] == "rate_limited"
    assert result["rows"] == []


def test_validator_filters_bad_values_and_preserves_valid_rows():
    raw_rows = [
        {
            "strike": "25000.0",
            "option_type": "CE",
            "iv": "15.33",
            "delta": "0.51",
            "gamma": "0.0008",
            "theta": "-14.2",
            "vega": "12.5",
            "trade_volume": "500",
        },
        # Invalid delta/gamma/iv get nulled independently; vega/theta remain valid.
        {
            "strike": "25000.0",
            "option_type": "PE",
            "iv": "-5",
            "delta": "1.9",
            "gamma": "-0.2",
            "theta": "-13.1",
            "vega": "12.0",
            "trade_volume": "-1",
        },
        # Invalid option type -> rejected row.
        {"strike": "25000", "option_type": "XX", "iv": "15.0"},
        # All Greek metrics invalid/missing -> rejected row.
        {"strike": "25100", "option_type": "CE", "iv": "NaN", "delta": "bad"},
    ]

    valid, rejected, health = validate_greek_rows(
        raw_rows,
        underlying="NIFTY",
        exchange="NFO",
        expiry="30DEC26",
        broker="angel",
        trading_date="2026-12-28",
        bucket_ts=1_766_900_100,
        fetched_at=1_766_900_105,
    )

    assert len(valid) == 2
    assert rejected == 2
    assert health["status"] == "partial"
    assert all(r["source"] == SOURCE_BROKER_LIVE for r in valid)
    ce, pe = valid
    assert ce["iv"] == 15.33
    assert pe["iv"] is None
    assert pe["delta"] is None
    assert pe["gamma"] is None
    assert pe["theta"] == -13.1
    assert pe["vega"] == 12.0
    assert pe["trade_volume"] is None
    assert "INVALID_IV" in health["issues"]
    assert "DELTA_OUT_OF_RANGE" in health["issues"]
    assert "NEGATIVE_GAMMA" in health["issues"]
    assert "INVALID_CONTRACT_KEY" in health["issues"]
    assert "EMPTY_GREEKS_ROW" in health["issues"]


def test_angel_greeks_rate_limit_bucket_is_isolated(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(angel_data, "GREEKS_MIN_INTERVAL", 5.0)
    monkeypatch.setattr(angel_data, "QUOTE_MIN_INTERVAL", 0.0)
    monkeypatch.setattr(angel_data, "_last_call_ts", {"quote": 0.0, "history": 0.0, "greeks": 0.0})
    slept: list[float] = []
    monkeypatch.setattr(angel_data.time, "sleep", lambda sec: slept.append(sec))

    angel_data._apply_rate_limit("greeks")
    angel_data._apply_rate_limit("quote")
    angel_data._apply_rate_limit("greeks")

    # Only the second greeks call sleeps (~5s); quote call is unaffected.
    assert len(slept) == 1
    assert 4.5 <= slept[0] <= 5.0
