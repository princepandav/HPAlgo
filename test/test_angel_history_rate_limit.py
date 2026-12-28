"""Regression tests for Angel One history throttling and optional OI skipping."""

from types import SimpleNamespace

import pandas as pd
import pytest

import broker.angel.api.data as angel_data
import services.history_service as history_service
import services.iv_chart_service as chart_service


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Too many requests", True),
        ("Access denied because of exceeding access rate", True),
        ("API rate limit exceeded", True),
        ("Invalid Token", False),
        ("No data found", False),
    ],
)
def test_is_rate_limit_text(text: str, expected: bool):
    assert angel_data._is_rate_limit_text(text) is expected


def test_angel_get_history_retries_too_many_requests_and_skips_oi(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(angel_data, "get_br_symbol", lambda s, e: s)
    monkeypatch.setattr(angel_data, "get_token", lambda s, e: "12345")
    penalties: list[tuple[str, float]] = []
    monkeypatch.setattr(
        angel_data, "_penalize_rate_limit", lambda cat, sec: penalties.append((cat, sec))
    )

    responses = iter(
        [
            {"status": False, "message": "Too many requests"},
            {
                "status": True,
                "data": [["2026-12-28T09:15:00+05:30", 100.0, 105.0, 99.0, 102.0, 500]],
            },
        ]
    )
    monkeypatch.setattr(angel_data, "get_api_response", lambda *a, **k: next(responses))

    oi_calls = 0

    def fake_oi(*args, **kwargs):
        nonlocal oi_calls
        oi_calls += 1
        return pd.DataFrame(columns=["timestamp", "oi"])

    handler = angel_data.BrokerData("tok")
    monkeypatch.setattr(handler, "get_oi_history", fake_oi)

    df = handler.get_history(
        "NIFTY29DEC2625200CE",
        "NFO",
        "5m",
        "2026-12-28",
        "2026-12-28",
        include_oi=False,
    )

    assert len(df) == 1
    assert penalties == [("history", 1.0)]
    assert oi_calls == 0
    assert int(df["oi"].iloc[0]) == 0


def test_angel_get_history_default_still_fetches_oi(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(angel_data, "get_br_symbol", lambda s, e: s)
    monkeypatch.setattr(angel_data, "get_token", lambda s, e: "12345")
    monkeypatch.setattr(
        angel_data,
        "get_api_response",
        lambda *a, **k: {
            "status": True,
            "data": [["2026-12-28T09:15:00+05:30", 100.0, 105.0, 99.0, 102.0, 500]],
        },
    )

    oi_calls = 0

    def fake_oi(*args, **kwargs):
        nonlocal oi_calls
        oi_calls += 1
        return pd.DataFrame(columns=["timestamp", "oi"])

    handler = angel_data.BrokerData("tok")
    monkeypatch.setattr(handler, "get_oi_history", fake_oi)

    df = handler.get_history("NIFTY29DEC2625200CE", "NFO", "5m", "2026-12-28", "2026-12-28")

    assert len(df) == 1
    assert oi_calls == 1


def test_history_service_forwards_include_oi_only_when_supported(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(history_service, "validate_symbol_exchange", lambda *a: (True, None))

    seen: list[bool | str] = []

    class ModernBrokerData:
        def __init__(self, auth_token):
            self.auth_token = auth_token

        def get_history(self, symbol, exchange, interval, start_date, end_date, include_oi=True):
            seen.append(include_oi)
            return pd.DataFrame({"timestamp": [1], "open": [1], "high": [1], "low": [1], "close": [1], "volume": [1]})

    class LegacyBrokerData:
        def __init__(self, auth_token):
            self.auth_token = auth_token

        def get_history(self, symbol, exchange, interval, start_date, end_date):
            seen.append("legacy")
            return pd.DataFrame({"timestamp": [1], "open": [1], "high": [1], "low": [1], "close": [1], "volume": [1]})

    monkeypatch.setattr(
        history_service, "import_broker_module", lambda _: SimpleNamespace(BrokerData=ModernBrokerData)
    )
    ok1, _, status1 = history_service.get_history_with_auth(
        "tok", None, "angel", "NIFTY29DEC2625200CE", "NFO", "5m", "2026-12-28", "2026-12-28", include_oi=False
    )
    assert (ok1, status1) == (True, 200)

    monkeypatch.setattr(
        history_service, "import_broker_module", lambda _: SimpleNamespace(BrokerData=LegacyBrokerData)
    )
    ok2, _, status2 = history_service.get_history_with_auth(
        "tok", None, "other", "NIFTY29DEC2625200CE", "NFO", "5m", "2026-12-28", "2026-12-28", include_oi=False
    )
    assert (ok2, status2) == (True, 200)
    assert seen == [False, "legacy"]


def test_iv_chart_requests_history_without_oi(monkeypatch: pytest.MonkeyPatch):
    include_oi_flags: list[bool | None] = []
    candles = [
        {"timestamp": 1_766_900_000, "open": 100.0, "high": 100.0, "low": 100.0, "close": 100.0, "volume": 100}
    ]

    def fake_history(symbol: str, **kwargs):
        include_oi_flags.append(kwargs.get("include_oi"))
        return True, {"status": "success", "data": candles}, 200

    monkeypatch.setattr(chart_service, "get_quotes", lambda **_: (True, {"data": {"ltp": 25000.0}}, 200))
    monkeypatch.setattr(chart_service, "get_available_strikes", lambda *_: [25000.0, 25200.0])
    monkeypatch.setattr(chart_service, "get_history", fake_history)

    ok, resp, status = chart_service.get_iv_chart_data(
        underlying="NIFTY",
        exchange="NSE_INDEX",
        expiry_date="30DEC26",
        interval="5m",
        api_key="test-key",
        strike=25200,
    )

    assert (ok, status) == (True, 200), resp
    assert include_oi_flags == [False, False, False, False, False]
