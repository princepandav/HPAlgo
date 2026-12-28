"""Phase 2 tests for L1 memory store, staggered collector, and query service."""

from __future__ import annotations

import threading
from datetime import datetime

import pytz
import pytest
from sqlalchemy.orm import scoped_session, sessionmaker

from database import live_greeks_db
from database.engine_factory import create_db_engine
from services.live_greeks import service as lg_service
from services.live_greeks.collector import LiveGreeksCollector
from services.live_greeks.memory_store import LiveGreeksMemoryStore
from services.live_greeks.models import LiveGreeksConfig, TargetSpec

IST = pytz.timezone("Asia/Kolkata")


@pytest.fixture
def temp_db(tmp_path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "lg_phase2.db"
    test_engine = create_db_engine(f"sqlite:///{db_file.as_posix()}")
    test_session = scoped_session(
        sessionmaker(autocommit=False, autoflush=False, bind=test_engine)
    )
    monkeypatch.setattr(live_greeks_db, "engine", test_engine)
    monkeypatch.setattr(live_greeks_db, "db_session", test_session)
    live_greeks_db.init_db()
    yield live_greeks_db
    test_session.remove()
    test_engine.dispose()


def _config(poll_seconds: int = 60, cooldown: int = 900) -> LiveGreeksConfig:
    return LiveGreeksConfig(
        enabled=True,
        targets=(
            TargetSpec("NIFTY", "NFO"),
            TargetSpec("SENSEX", "BFO"),
        ),
        poll_seconds=poll_seconds,
        retention_days=30,
        unsupported_cooldown_sec=cooldown,
    )


def _sample_row(strike: float = 25000.0, option_type: str = "CE", iv: str = "15.2") -> dict:
    return {
        "strike": str(strike),
        "option_type": option_type,
        "iv": iv,
        "delta": "0.51" if option_type == "CE" else "-0.49",
        "gamma": "0.0008",
        "theta": "-14.2",
        "vega": "12.5",
        "trade_volume": "100",
    }


def _make_collector(temp_db, **overrides):
    store = overrides.pop("store", LiveGreeksMemoryStore())
    state = {
        "clock": 100.0,
        "auth": ("angel", "tok"),
        "day": "2026-12-28",
        "now": datetime(2026, 12, 28, 10, 0, tzinfo=IST),
        "market_open": True,
        "expiries": {
            "NIFTY": ["29-DEC-26", "05-JAN-27"],
            "SENSEX": ["31-DEC-26", "07-JAN-27"],
        },
    }
    calls: list[tuple[str, str, str]] = []

    class FakeHandler:
        def get_live_option_greeks(self, underlying, exchange, expiry_date):
            calls.append((underlying, exchange, expiry_date))
            if underlying == "SENSEX":
                return {
                    "status": "unsupported",
                    "rows": [],
                    "code": "AB9019",
                    "message": "No Data Available",
                }
            return {
                "status": "ok",
                "rows": [_sample_row(25000.0, "CE"), _sample_row(25000.0, "PE")],
                "code": "",
                "message": "SUCCESS",
            }

    handler_factory = overrides.pop("handler_factory", lambda b, t: FakeHandler())
    collector = LiveGreeksCollector(
        config=_config(),
        store=store,
        db_module=temp_db,
        auth_provider=lambda: state["auth"],
        handler_factory=handler_factory,
        expiry_resolver=lambda target: [
            e.replace("-", "").upper() for e in state["expiries"].get(target.underlying, [])
        ],
        market_open_checker=lambda now_ist, ex: state["market_open"],
        trading_date_provider=lambda: state["day"],
        now_provider=lambda: state["now"],
        clock=lambda: state["clock"],
        **overrides,
    )
    return collector, store, state, calls


def test_waiting_for_auth_transitions_to_running(temp_db):
    collector, _, state, calls = _make_collector(temp_db)
    state["auth"] = (None, None)

    wait = collector.run_step()
    assert wait == 30.0
    assert collector.get_status()["state"] == "waiting_for_auth"
    assert calls == []

    state["auth"] = ("angel", "tok")
    wait2 = collector.run_step()
    assert wait2 == 15.0  # 60s / 4 open slots
    assert collector.get_status()["state"] == "running"
    assert calls == [("NIFTY", "NFO", "29DEC26")]


def test_staggered_cycle_puts_sensex_on_cooldown_while_nifty_records(temp_db):
    collector, store, state, calls = _make_collector(temp_db)

    # 4 staggered steps across 60s (15s apart): NIFTY cur, NIFTY next, SENSEX cur, SENSEX next.
    for _ in range(4):
        assert collector.run_step() == 15.0
        state["clock"] += 15.0

    assert calls == [
        ("NIFTY", "NFO", "29DEC26"),
        ("NIFTY", "NFO", "05JAN27"),
        ("SENSEX", "BFO", "31DEC26"),
        ("SENSEX", "BFO", "07JAN27"),
    ]

    # Next full minute: SENSEX stays on 15m cooldown (no broker call), NIFTY keeps recording.
    state["now"] = datetime(2026, 12, 28, 10, 1, tzinfo=IST)
    calls.clear()
    for _ in range(4):
        collector.run_step()
        state["clock"] += 15.0

    assert calls == [
        ("NIFTY", "NFO", "29DEC26"),
        ("NIFTY", "NFO", "05JAN27"),
    ]

    snap = lg_service.get_snapshot("NIFTY", "NFO", "29DEC26", store=store, db_module=temp_db)
    assert snap["data_location"] == "memory"
    assert len(snap["rows"]) == 2
    assert snap["source"] == "broker_live"

    sensex_snap = lg_service.get_snapshot("SENSEX", "BFO", "31DEC26", store=store, db_module=temp_db)
    assert sensex_snap["data_location"] == "empty"
    assert sensex_snap["health"]["status"] == "unsupported_on_broker"


def test_market_closed_skips_poll_and_prunes_once_after_close(temp_db, monkeypatch: pytest.MonkeyPatch):
    prune_calls: list[int] = []
    monkeypatch.setattr(
        temp_db, "prune_old_trading_dates", lambda keep_days: prune_calls.append(keep_days) or 0
    )
    collector, _, state, calls = _make_collector(temp_db)
    state["market_open"] = False
    state["now"] = datetime(2026, 12, 28, 15, 45, tzinfo=IST)

    collector.run_step()
    collector.run_step()

    assert calls == []
    assert collector.get_status()["state"] == "market_closed"
    assert prune_calls == [30]


def test_rollover_promotes_next_expiry_and_preserves_history(temp_db):
    collector, store, state, calls = _make_collector(temp_db)

    # Day 1: record both 29DEC26 (current) and 05JAN27 (next).
    collector.run_step()
    collector.run_step()
    assert calls == [("NIFTY", "NFO", "29DEC26"), ("NIFTY", "NFO", "05JAN27")]

    # Day 2 rollover after 03:00 IST: 29DEC26 expired, 05JAN27 promoted to current!
    state["day"] = "2026-12-30"
    state["now"] = datetime(2026, 12, 30, 9, 20, tzinfo=IST)
    state["expiries"]["NIFTY"] = ["05-JAN-27", "12-JAN-27"]
    calls.clear()

    collector.run_step()
    assert calls == [("NIFTY", "NFO", "05JAN27")]
    status = collector.get_status()
    nifty_slots = [s for s in status["slots"] if s["underlying"] == "NIFTY"]
    assert [(s["expiry"], s["expiry_slot"]) for s in nifty_slots] == [
        ("05JAN27", "current"),
        ("12JAN27", "next"),
    ]

    # Query service merges Day 1 SQLite history + Day 2 L1 RAM for 05JAN27 seamlessly!
    series = lg_service.get_series(
        "NIFTY", "NFO", "05JAN27", 25000.0, days=5, store=store, db_module=temp_db
    )
    assert len(series["series"]["CE"]) == 2
    assert [pt["trading_date"] for pt in series["series"]["CE"]] == ["2026-12-28", "2026-12-30"]


def test_collector_start_and_graceful_stop(temp_db):
    collector, _, state, _ = _make_collector(temp_db)
    state["market_open"] = False
    ready = threading.Event()
    ready.set()

    assert collector.start(db_ready=ready, use_file_lock=False) is True
    assert collector.start(db_ready=ready, use_file_lock=False) is False
    collector.stop(timeout=2.0)
    assert collector.get_status()["state"] == "stopped"


def test_unsupported_broker_is_reported_without_fallback(temp_db):
    class NoGreeksHandler:
        pass

    collector, _, _, _ = _make_collector(temp_db, handler_factory=lambda b, t: NoGreeksHandler())
    assert collector.run_step() == 60.0
    assert collector.get_status()["state"] == "unsupported_broker"
