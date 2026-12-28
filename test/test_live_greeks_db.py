"""Phase 1 tests for dedicated SQLite live_greeks_db storage."""

from __future__ import annotations

from sqlalchemy.orm import scoped_session, sessionmaker
import pytest

from database import live_greeks_db
from database.engine_factory import create_db_engine


@pytest.fixture
def temp_greeks_db(tmp_path, monkeypatch: pytest.MonkeyPatch):
    db_file = tmp_path / "live_greeks_test.db"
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


def _row(
    *,
    trading_date: str = "2026-12-28",
    bucket_ts: int = 1_766_900_100,
    underlying: str = "NIFTY",
    exchange: str = "NFO",
    expiry: str = "30DEC26",
    strike: float = 25000.0,
    option_type: str = "CE",
    iv: float | None = 15.2,
    delta: float | None = 0.51,
) -> dict:
    return {
        "trading_date": trading_date,
        "bucket_ts": bucket_ts,
        "fetched_at": bucket_ts + 4,
        "underlying": underlying,
        "exchange": exchange,
        "expiry": expiry,
        "strike": strike,
        "option_type": option_type,
        "iv": iv,
        "delta": delta,
        "gamma": 0.0008,
        "theta": -14.2,
        "vega": 12.5,
        "trade_volume": 1000.0,
        "broker": "angel",
        "source": "broker_live",
    }


def test_upsert_is_idempotent_and_returns_latest_snapshot(temp_greeks_db):
    rows = [
        _row(bucket_ts=1_766_900_100, option_type="CE", iv=15.0),
        _row(bucket_ts=1_766_900_100, option_type="PE", iv=15.1, delta=-0.49),
        _row(bucket_ts=1_766_900_160, option_type="CE", iv=15.4),
        _row(bucket_ts=1_766_900_160, option_type="PE", iv=15.5, delta=-0.48),
    ]
    assert temp_greeks_db.upsert_greek_snapshot(rows) == 4
    # Re-inserting the exact same minute buckets must not duplicate rows.
    assert temp_greeks_db.upsert_greek_snapshot(rows) == 0

    latest_ts, latest_rows = temp_greeks_db.get_latest_snapshot("NIFTY", "NFO", "30DEC26")
    assert latest_ts == 1_766_900_160
    assert [r["option_type"] for r in latest_rows] == ["CE", "PE"]
    assert latest_rows[0]["iv"] == 15.4


def test_get_greek_series_and_recorded_expiries(temp_greeks_db):
    rows = [
        _row(trading_date="2026-12-24", bucket_ts=1_766_550_000, expiry="30DEC26", iv=14.0),
        _row(trading_date="2026-12-26", bucket_ts=1_766_720_000, expiry="30DEC26", iv=14.5),
        _row(trading_date="2026-12-28", bucket_ts=1_766_900_000, expiry="30DEC26", iv=15.0),
        _row(trading_date="2026-12-28", bucket_ts=1_766_900_000, expiry="06JAN27", iv=13.2),
        _row(
            trading_date="2026-12-28",
            bucket_ts=1_766_900_000,
            expiry="30DEC26",
            strike=25100.0,
            iv=16.0,
        ),
    ]
    temp_greeks_db.upsert_greek_snapshot(rows)

    series = temp_greeks_db.get_greek_series("NIFTY", "NFO", "30DEC26", 25000.0, days=2)
    assert [r["trading_date"] for r in series] == ["2026-12-26", "2026-12-28"]
    assert [r["iv"] for r in series] == [14.5, 15.0]

    expiries = temp_greeks_db.get_recorded_expiries("NIFTY", "NFO")
    assert {item["expiry"] for item in expiries} == {"30DEC26", "06JAN27"}
    current = next(item for item in expiries if item["expiry"] == "30DEC26")
    assert current["bucket_count"] == 3
    assert current["row_count"] == 4


def test_prune_old_trading_dates_keeps_exact_distinct_sessions(temp_greeks_db):
    dates = ["2026-12-21", "2026-12-22", "2026-12-24", "2026-12-28"]
    for idx, day in enumerate(dates):
        ts = 1_766_300_000 + idx * 86_400
        temp_greeks_db.upsert_greek_snapshot([_row(trading_date=day, bucket_ts=ts)])
        temp_greeks_db.record_poll_log(
            {
                "trading_date": day,
                "bucket_ts": ts,
                "underlying": "NIFTY",
                "exchange": "NFO",
                "expiry": "30DEC26",
                "expiry_slot": "current",
                "broker": "angel",
                "status": "ok",
                "row_count": 1,
                "rejected_count": 0,
                "latency_ms": 120,
            }
        )

    deleted = temp_greeks_db.prune_old_trading_dates(keep_days=2, batch_size=1)
    # 2 old dates pruned from BOTH live_option_greeks and live_greeks_poll_log.
    assert deleted == 4

    remaining = temp_greeks_db.get_greek_series("NIFTY", "NFO", "30DEC26", 25000.0, days=10)
    assert [r["trading_date"] for r in remaining] == ["2026-12-24", "2026-12-28"]
