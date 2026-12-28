"""Phase 3 tests for Live Broker Option Greeks Flask blueprint validation & routes."""

from __future__ import annotations

from flask import Flask
import pytest

import blueprints.live_greeks as lg_bp_module


@pytest.fixture
def lg_client(monkeypatch: pytest.MonkeyPatch):
    app = Flask(__name__)
    app.secret_key = "test-secret"
    app.register_blueprint(lg_bp_module.live_greeks_bp)
    monkeypatch.setattr("utils.session.is_session_valid", lambda: True)
    return app.test_client()


def test_status_returns_service_snapshot(lg_client, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        lg_bp_module.live_greeks_service,
        "get_status",
        lambda: {"state": "running", "broker": "angel", "poll_seconds": 60, "slots": []},
    )
    resp = lg_client.get("/live-greeks/api/status")
    assert resp.status_code == 200
    assert resp.get_json() == {
        "status": "success",
        "data": {"state": "running", "broker": "angel", "poll_seconds": 60, "slots": []},
    }


def test_expiries_and_snapshot_forward_normalized_inputs(
    lg_client, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(
        lg_bp_module.live_greeks_service,
        "get_expiries",
        lambda u, ex: {"underlying": u, "exchange": ex, "expiries": []},
    )
    monkeypatch.setattr(
        lg_bp_module.live_greeks_service,
        "get_snapshot",
        lambda u, ex, exp: {"underlying": u, "exchange": ex, "expiry": exp, "rows": []},
    )

    r1 = lg_client.post(
        "/live-greeks/api/expiries", json={"underlying": "nifty", "exchange": "nfo"}
    )
    assert r1.status_code == 200
    assert r1.get_json()["data"] == {"underlying": "NIFTY", "exchange": "NFO", "expiries": []}

    r2 = lg_client.post(
        "/live-greeks/api/snapshot",
        json={"underlying": "NIFTY", "exchange": "NFO", "expiry": "29-dec-26"},
    )
    assert r2.status_code == 200
    assert r2.get_json()["data"]["expiry"] == "29DEC26"


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"underlying": "NIFTY", "exchange": "INVALID", "expiry": "29DEC26", "strike": 25000, "days": 1},
        {"underlying": "NIFTY", "exchange": "NFO", "expiry": "2026-12-29", "strike": 25000, "days": 1},
        {"underlying": "NIFTY", "exchange": "NFO", "expiry": "29DEC26", "strike": -10, "days": 1},
        {"underlying": "NIFTY", "exchange": "NFO", "expiry": "29DEC26", "strike": True, "days": 1},
        {"underlying": "NIFTY", "exchange": "NFO", "expiry": "29DEC26", "strike": "25000", "days": 1},
        {"underlying": "NIFTY", "exchange": "NFO", "expiry": "29DEC26", "strike": 25000, "days": 0},
        {"underlying": "NIFTY", "exchange": "NFO", "expiry": "29DEC26", "strike": 25000, "days": 31},
        {"underlying": "NIFTY", "exchange": "NFO", "expiry": "29DEC26", "strike": 25000, "days": True},
    ],
)
def test_series_rejects_invalid_inputs_with_400(lg_client, payload):
    resp = lg_client.post("/live-greeks/api/series", json=payload)
    assert resp.status_code == 400
    assert resp.get_json()["status"] == "error"


def test_series_accepts_valid_request(lg_client, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        lg_bp_module.live_greeks_service,
        "get_series",
        lambda u, ex, exp, strike, days=1: {
            "underlying": u,
            "exchange": ex,
            "expiry": exp,
            "strike": strike,
            "days": days,
            "series": {"CE": [], "PE": []},
        },
    )
    resp = lg_client.post(
        "/live-greeks/api/series",
        json={
            "underlying": "NIFTY",
            "exchange": "NFO",
            "expiry": "29DEC26",
            "strike": 25000,
            "days": 5,
        },
    )
    assert resp.status_code == 200
    assert resp.get_json()["data"]["strike"] == 25000.0
    assert resp.get_json()["data"]["days"] == 5
