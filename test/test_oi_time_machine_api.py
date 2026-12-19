# -*- coding: utf-8 -*-
"""
API Blueprint & Service Tests for OI Time Machine (/oitimemachine and /oitimemachine/api/*).
Matches HP Algo's isolated Flask blueprint test pattern without invoking utils/env_check.py.
"""

from __future__ import annotations

import pytest
from flask import Flask

import blueprints.oi_time_machine as bp_mod
import blueprints.react_app as react_mod
import services.oi_time_machine_service as svc
from test_oi_time_machine_service import MockOpenAlgoClient


@pytest.fixture
def client_env(monkeypatch, tmp_path):
    mock_sdk = MockOpenAlgoClient()

    class _FakeInternal:
        def __init__(self, api_key: str) -> None:
            self.api_key = api_key

        def expiry(self, **kwargs):
            return mock_sdk.expiry(**kwargs)

        def instruments(self, **kwargs):
            return mock_sdk.instruments(**kwargs)

        def multiquotes(self, **kwargs):
            return mock_sdk.multiquotes(**kwargs)

        def history(self, **kwargs):
            return mock_sdk.history(**kwargs)

        def oi_history(self, **kwargs):
            return mock_sdk.oi_history(**kwargs)

    monkeypatch.setattr(svc, "InternalOpenAlgoClient", _FakeInternal)
    orig_init = svc.OITimeMachineConfig

    def _tmp_cfg(**kwargs):
        kwargs.setdefault("db_path", str(tmp_path / "oi_time_machine.duckdb"))
        kwargs.setdefault("history_delay_seconds", 0.0)
        return orig_init(**kwargs)

    monkeypatch.setattr(svc, "OITimeMachineConfig", _tmp_cfg)
    svc._ENGINES.clear()

    monkeypatch.setattr(bp_mod, "get_api_key_for_tradingview", lambda user: "test-api-key")
    monkeypatch.setattr("utils.session.is_session_valid", lambda: True)

    app = Flask(__name__)
    app.secret_key = "test-secret-oi-time-machine"
    app.config["TESTING"] = True
    app.register_blueprint(bp_mod.oi_time_machine_bp)
    app.register_blueprint(react_mod.react_bp)

    with app.test_client() as test_client:
        with test_client.session_transaction() as sess:
            sess["logged_in"] = True
            sess["user"] = "tester"
        yield test_client, mock_sdk, monkeypatch

    svc._ENGINES.clear()


def test_oi_time_machine_dashboard_and_auth_guards(client_env, monkeypatch):
    client, _mock_sdk, monkeypatch = client_env

    # /oitimemachine is registered on react_bp (same 3-way registration as Strike Profile & OI Profile)
    rules = {r.rule for r in client.application.url_map.iter_rules()}
    assert "/oitimemachine" in rules
    monkeypatch.setattr(react_mod, "serve_react_app", lambda: ("react-spa-ok", 200))
    r_html = client.get("/oitimemachine")
    assert r_html.status_code == 200
    assert r_html.get_data(as_text=True) == "react-spa-ok"

    # Strict JSON input & type validation checks return 400
    r_bad_und = client.post("/oitimemachine/api/scan", json={"underlying": "BAD$SYM", "exchange": "NFO"})
    assert r_bad_und.status_code == 400

    r_bad_body = client.post("/oitimemachine/api/scan", json=["not", "an", "object"])
    assert r_bad_body.status_code == 400

    r_bad_bool = client.post("/oitimemachine/api/scan", json={"underlying": "NIFTY", "force_refresh": "yes"})
    assert r_bad_bool.status_code == 400

    r_bad_strike = client.post("/oitimemachine/api/strike", json={"underlying": "NIFTY", "strike": "abc"})
    assert r_bad_strike.status_code == 400

    r_bad_strike_bool = client.post("/oitimemachine/api/strike", json={"underlying": "NIFTY", "strike": True})
    assert r_bad_strike_bool.status_code == 400

    r_bad_ivl = client.post("/oitimemachine/api/backfill", json={"underlying": "NIFTY", "interval": "7m"})
    assert r_bad_ivl.status_code == 400

    r_bad_chart_ivl = client.post("/oitimemachine/api/chart", json={"underlying": "NIFTY", "interval": "2m"})
    assert r_bad_chart_ivl.status_code == 400

    r_bad_chart_tier = client.post("/oitimemachine/api/chart", json={"underlying": "NIFTY", "interval": "3m", "expiry_tier": "INVALID"})
    assert r_bad_chart_tier.status_code == 400

    r_bad_action = client.post("/oitimemachine/api/chart", json={"underlying": "NIFTY", "interval": "3m", "action": "bogus"})
    assert r_bad_action.status_code == 400

    r_bad_limit = client.post("/oitimemachine/api/chart", json={"underlying": "NIFTY", "interval": "3m", "bars_limit": True})
    assert r_bad_limit.status_code == 400

    # Out-of-bounds integers must be refused with 400 (never silently clamped)
    assert client.post("/oitimemachine/api/timestamps", json={"underlying": "NIFTY", "limit": 0}).status_code == 400
    assert client.post("/oitimemachine/api/timestamps", json={"underlying": "NIFTY", "limit": 5000}).status_code == 400
    assert client.post("/oitimemachine/api/backfill", json={"underlying": "NIFTY", "days_back": 99}).status_code == 400
    assert client.post("/oitimemachine/api/backfill", json={"underlying": "NIFTY", "top_strikes": 1}).status_code == 400
    assert client.post("/oitimemachine/api/chart", json={"underlying": "NIFTY", "interval": "3m", "bars_limit": 5}).status_code == 400
    assert client.post("/oitimemachine/api/chart", json={"underlying": "NIFTY", "interval": "3m", "bars_limit": 9999}).status_code == 400

    # Unauthenticated AJAX request gets 401
    monkeypatch.setattr("utils.session.is_session_valid", lambda: False)
    with client.session_transaction() as sess:
        sess.clear()
    r_unauth = client.post("/oitimemachine/api/scan", json={"underlying": "NIFTY", "exchange": "NFO"})
    assert r_unauth.status_code == 401


def test_oi_time_machine_endpoints_end_to_end(client_env, tmp_path):
    client, mock_sdk, _monkeypatch = client_env

    # 1. Live scan #1 (Hybrid L1 RAM + L2 DuckDB, Single-Expiry target + All-Expiry discovery)
    r1 = client.post("/oitimemachine/api/scan", json={"underlying": "NIFTY", "exchange": "NFO", "interval": "3m"})
    assert r1.status_code == 200
    d1 = r1.get_json()
    assert d1["status"] == "success"
    assert d1["summary"]["total_pe_seated_cr"] > 0
    assert len(d1["expiries"]) == 1
    assert d1["expiries"][0]["expiry"] == "24DEC26"
    assert len(d1.get("available_expiries", [])) >= 3
    assert d1["chart_patch"]["interval"] == "3m"
    assert d1["chart_patch"]["current_expiry"] == "24DEC26"
    assert d1["data_health"]["status"] == "OK"
    assert d1["data_health"]["persisted"] is True
    assert d1["storage"]["mode"] == "HYBRID"
    assert d1["storage"]["db_persisted"] is True
    assert len(d1["chart_patch"]["ladder_bucket"]["strikes"]) >= 5
    assert (tmp_path / "oi_time_machine.duckdb").exists()

    # 2. Live scan #2 (advance spot/OI)
    mock_sdk.step = 1
    r2 = client.post("/oitimemachine/api/scan", json={"underlying": "NIFTY", "exchange": "NFO", "interval": "3m"})
    assert r2.status_code == 200
    d2 = r2.get_json()
    assert len(d2["timestamps"]) >= 2

    # 3. Timestamps & snapshot as_of
    r_ts = client.post("/oitimemachine/api/timestamps", json={"underlying": "NIFTY", "exchange": "NFO"})
    assert r_ts.status_code == 200
    stamps = r_ts.get_json()["timestamps"]
    assert len(stamps) >= 2

    r_snap = client.post(
        "/oitimemachine/api/snapshot",
        json={"underlying": "NIFTY", "exchange": "NFO", "as_of": stamps[0]["ts"]},
    )
    assert r_snap.status_code == 200
    assert r_snap.get_json()["is_time_travel"] is True

    # 4. Strike State Machine inspection (CE + PE legs for Current Expiry, filtered by expiry)
    r_strike = client.post(
        "/oitimemachine/api/strike",
        json={"underlying": "NIFTY", "exchange": "NFO", "strike": 24900, "expiry": "24DEC26"},
    )
    assert r_strike.status_code == 200
    s_json = r_strike.get_json()
    assert s_json["status"] == "success"
    assert s_json["expiry"] == "24DEC26"
    assert len(s_json["states"]) == 2
    assert {st["expiry"] for st in s_json["states"]} == {"24DEC26"}

    r_strike_other = client.post(
        "/oitimemachine/api/strike",
        json={"underlying": "NIFTY", "exchange": "NFO", "strike": 24900, "expiry": "31DEC26"},
    )
    assert r_strike_other.status_code == 200
    assert r_strike_other.get_json()["states"] == []

    # 5. Selective Historical Backfill (Current Expiry Only, 3m, OI-only)
    r_bf = client.post(
        "/oitimemachine/api/backfill",
        json={
            "underlying": "NIFTY",
            "exchange": "NFO",
            "days_back": 2,
            "interval": "3m",
            "top_strikes": 3,
            "current_expiry_only": True,
            "oi_only": True,
            "progressive": True,
        },
    )
    assert r_bf.status_code == 200
    bf_json = r_bf.get_json()
    assert bf_json["status"] == "success"
    assert bf_json["oi_only"] is True
    assert bf_json["contracts_fetched"] == 6
    assert "data_health" in bf_json

    # 6. Chart endpoints return selected expiry from RAM + expiry switching + scroll_left
    r_c3 = client.post(
        "/oitimemachine/api/chart",
        json={"underlying": "NIFTY", "exchange": "NFO", "interval": "3m"},
    )
    assert r_c3.status_code == 200
    c3 = r_c3.get_json()
    assert c3["status"] == "success"
    assert "data_health" in c3
    assert c3["interval"] == "3m"
    assert c3["expiry_tier"] in ("SELECTED", "CURRENT")
    assert c3["current_expiry"] == "24DEC26"
    assert len(c3.get("available_expiries", [])) >= 3
    assert "coverage" in c3
    assert c3["underlying_exchange"] == "NSE_INDEX"
    assert c3["spot_levels"]["max_pain_strike"] > 0
    assert c3["spot_levels"]["expected_high"] > c3["spot_levels"]["spot_price"]
    assert len(c3["candles"]) >= 4
    assert len(c3["strikes"]) >= 5
    first_oi_bar = next(c for c in c3["candles"] if c["has_oi"])
    assert str(first_oi_bar["ts"]) in c3["ladder_by_ts"]

    # Switching expiry fetches selected expiry on-demand into L1 RAM + L2 DuckDB
    r_m = client.post(
        "/oitimemachine/api/chart",
        json={
            "underlying": "NIFTY",
            "exchange": "NFO",
            "interval": "3m",
            "expiry": "31DEC26",
            "action": "ensure_live",
            "refresh_spot": True,
        },
    )
    assert r_m.status_code == 200
    cm = r_m.get_json()
    assert cm["status"] == "success"
    assert cm["current_expiry"] == "31DEC26"
    assert cm["storage"]["mode"] == "HYBRID"
    assert (tmp_path / "oi_time_machine.duckdb").exists()

    # Simulate restart by clearing RAM engine cache -> DuckDB hydrates back into L1 RAM cleanly
    svc._ENGINES.clear()
    r_restart_snap = client.post(
        "/oitimemachine/api/snapshot",
        json={"underlying": "NIFTY", "exchange": "NFO", "expiry": "24DEC26"},
    )
    assert r_restart_snap.status_code == 200
    r_restart_ts = client.post("/oitimemachine/api/timestamps", json={"underlying": "NIFTY", "exchange": "NFO"})
    assert r_restart_ts.status_code == 200
    assert len(r_restart_ts.get_json()["timestamps"]) >= 2
    r_restart_chart = client.post(
        "/oitimemachine/api/chart",
        json={"underlying": "NIFTY", "exchange": "NFO", "interval": "3m", "expiry": "24DEC26", "action": "load"},
    )
    assert r_restart_chart.status_code == 200
    rc_json = r_restart_chart.get_json()
    assert rc_json["storage"]["source"] == "DB+RAM"
    assert rc_json["storage"]["db_bars_loaded"] >= 1

    # Scroll-left endpoint loads older chunk cleanly
    r_left = client.post(
        "/oitimemachine/api/chart",
        json={
            "underlying": "NIFTY",
            "exchange": "NFO",
            "interval": "3m",
            "expiry": "31DEC26",
            "action": "scroll_left",
            "before_ts": cm["candles"][0]["ts"],
            "refresh_spot": False,
        },
    )
    assert r_left.status_code == 200
    assert r_left.get_json()["status"] == "success"

    r_c1 = client.post(
        "/oitimemachine/api/chart",
        json={"underlying": "NIFTY", "exchange": "NFO", "interval": "1m", "refresh_spot": True},
    )
    assert r_c1.status_code == 200
    c1 = r_c1.get_json()
    assert c1["status"] == "success"
    assert c1["interval"] == "1m"
    assert c1["current_expiry"] == "24DEC26"
    assert len(c1["candles"]) >= 6


def test_internal_client_fast_multiquotes_and_oi_history(monkeypatch):
    import pandas as pd

    calls = {"multiquotes_svc": 0, "broker_mq": 0, "broker_oi": 0, "rate_bg": []}

    class _FakeBrokerData:
        def __init__(self, auth_token: str, feed_token: str | None = None) -> None:
            self.auth_token = auth_token
            self.feed_token = feed_token

        def get_multiquotes(self, clean_symbols):
            calls["broker_mq"] += 1
            return [
                {"symbol": s["symbol"], "exchange": s["exchange"], "data": {"ltp": 100.0, "oi": 50000}}
                for s in clean_symbols
            ]

        def get_oi_history(self, symbol: str, exchange: str, interval: str, start_date: str, end_date: str):
            calls["broker_oi"] += 1
            return pd.DataFrame([{"timestamp": 1797585300, "oi": 650000}])

    class _FakeBrokerModule:
        BrokerData = _FakeBrokerData

    monkeypatch.setattr(svc, "get_auth_token_broker", lambda api_key, include_feed_token=True: ("auth", "feed", "angel"))
    monkeypatch.setattr(svc, "import_broker_module", lambda broker_name: _FakeBrokerModule)
    monkeypatch.setattr(svc, "get_multiquotes", lambda **kw: calls.__setitem__("multiquotes_svc", calls["multiquotes_svc"] + 1))
    monkeypatch.setattr(svc, "_enforce_rate_limit", lambda *, background=False: calls["rate_bg"].append(background))

    internal = svc.InternalOpenAlgoClient("unit-api-key")
    mq_res = internal.multiquotes(symbols=[{"symbol": "NIFTY24DEC2625000PE", "exchange": "NFO"}])
    assert mq_res["status"] == "success"
    assert len(mq_res["results"]) == 1
    assert calls["broker_mq"] == 1
    assert calls["multiquotes_svc"] == 0

    oi_df = internal.oi_history(
        symbol="NIFTY24DEC2625000PE",
        exchange="NFO",
        interval="3m",
        start_date="2026-12-18",
        end_date="2026-12-18",
        background=True,
    )
    assert isinstance(oi_df, pd.DataFrame)
    assert not oi_df.empty
    assert int(oi_df["oi"].iloc[0]) == 650000
    assert calls["broker_oi"] == 1
    assert calls["rate_bg"] == [True]
