"""SQLite storage for recorded broker-native live Option Greeks snapshots.

Uses a dedicated SQLite file (`db/live_greeks.db` by default) via OpenAlgo's
shared `create_db_engine(...)` factory so it inherits NullPool,
`check_same_thread=False`, WAL journal mode, `synchronous=NORMAL`, and the
non-blocking lock retry listener from `database/__init__.py` without sharing
write locks with `openalgo.db` (auth, orders, strategies).
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from sqlalchemy import (
    Column,
    Float,
    Index,
    Integer,
    String,
    UniqueConstraint,
    delete,
    distinct,
    func,
    select,
    text,
)
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import declarative_base, scoped_session, sessionmaker

from database.engine_factory import create_db_engine
from utils.logging import get_logger

logger = get_logger(__name__)

_DEFAULT_DB_PATH = Path("db") / "live_greeks.db"
LIVE_GREEKS_DATABASE_URL = os.getenv(
    "LIVE_GREEKS_DATABASE_URL", f"sqlite:///{_DEFAULT_DB_PATH.as_posix()}"
)

if LIVE_GREEKS_DATABASE_URL.startswith("sqlite:///"):
    _db_file = LIVE_GREEKS_DATABASE_URL.removeprefix("sqlite:///")
    if _db_file and _db_file != ":memory:":
        Path(_db_file).parent.mkdir(parents=True, exist_ok=True)

engine = create_db_engine(LIVE_GREEKS_DATABASE_URL)
db_session = scoped_session(sessionmaker(autocommit=False, autoflush=False, bind=engine))
Base = declarative_base()

_BATCH_INSERT_SIZE = 500


class LiveOptionGreek(Base):
    """One validated CE or PE broker Greek snapshot inside a 60s bucket."""

    __tablename__ = "live_option_greeks"

    id = Column(Integer, primary_key=True, autoincrement=True)
    trading_date = Column(String(10), nullable=False)
    bucket_ts = Column(Integer, nullable=False)
    fetched_at = Column(Integer, nullable=False)
    underlying = Column(String(32), nullable=False)
    exchange = Column(String(16), nullable=False)
    expiry = Column(String(16), nullable=False)
    strike = Column(Float, nullable=False)
    option_type = Column(String(4), nullable=False)
    iv = Column(Float, nullable=True)
    delta = Column(Float, nullable=True)
    gamma = Column(Float, nullable=True)
    theta = Column(Float, nullable=True)
    vega = Column(Float, nullable=True)
    trade_volume = Column(Float, nullable=True)
    broker = Column(String(32), nullable=False)
    source = Column(String(32), nullable=False)

    __table_args__ = (
        UniqueConstraint(
            "underlying",
            "exchange",
            "expiry",
            "strike",
            "option_type",
            "bucket_ts",
            name="uq_live_greek_leg_bucket",
        ),
        Index(
            "idx_lg_series",
            "underlying",
            "exchange",
            "expiry",
            "strike",
            "option_type",
            "bucket_ts",
        ),
        Index("idx_lg_date", "trading_date"),
        Index("idx_lg_latest", "underlying", "exchange", "expiry", "bucket_ts"),
    )

    def to_dict(self) -> dict[str, Any]:
        """Serialize one row into a JSON-friendly dictionary."""
        return {
            "trading_date": self.trading_date,
            "bucket_ts": self.bucket_ts,
            "fetched_at": self.fetched_at,
            "underlying": self.underlying,
            "exchange": self.exchange,
            "expiry": self.expiry,
            "strike": self.strike,
            "option_type": self.option_type,
            "iv": self.iv,
            "delta": self.delta,
            "gamma": self.gamma,
            "theta": self.theta,
            "vega": self.vega,
            "trade_volume": self.trade_volume,
            "broker": self.broker,
            "source": self.source,
        }


class LiveGreeksPollLog(Base):
    """Audit log entry for each broker Option Greeks poll attempt."""

    __tablename__ = "live_greeks_poll_log"

    id = Column(Integer, primary_key=True, autoincrement=True)
    trading_date = Column(String(10), nullable=False)
    bucket_ts = Column(Integer, nullable=False)
    underlying = Column(String(32), nullable=False)
    exchange = Column(String(16), nullable=False)
    expiry = Column(String(16), nullable=False)
    expiry_slot = Column(String(16), nullable=False)
    broker = Column(String(32), nullable=False)
    status = Column(String(32), nullable=False)
    row_count = Column(Integer, nullable=False, default=0)
    rejected_count = Column(Integer, nullable=False, default=0)
    latency_ms = Column(Integer, nullable=True)
    error_message = Column(String(512), nullable=True)

    __table_args__ = (
        Index("idx_lg_poll_date", "trading_date"),
        Index("idx_lg_poll_target", "underlying", "exchange", "expiry", "bucket_ts"),
    )


def init_db() -> None:
    """Create Live Option Greeks tables and indexes idempotently."""
    Base.metadata.create_all(bind=engine)


def upsert_greek_snapshot(rows: list[dict[str, Any]]) -> int:
    """Insert validated Greek snapshot rows idempotently (`ON CONFLICT DO NOTHING`).

    Args:
        rows: Validated dicts matching `LiveOptionGreek` columns.

    Returns:
        Number of newly inserted rows.
    """
    if not rows:
        return 0
    inserted = 0
    session = db_session()
    try:
        for start in range(0, len(rows), _BATCH_INSERT_SIZE):
            chunk = rows[start : start + _BATCH_INSERT_SIZE]
            stmt = sqlite_insert(LiveOptionGreek).values(chunk)
            stmt = stmt.on_conflict_do_nothing(
                index_elements=[
                    "underlying",
                    "exchange",
                    "expiry",
                    "strike",
                    "option_type",
                    "bucket_ts",
                ]
            )
            result = session.execute(stmt)
            if result.rowcount and result.rowcount > 0:
                inserted += result.rowcount
        session.commit()
        return inserted
    except Exception:
        session.rollback()
        raise
    finally:
        db_session.remove()


def record_poll_log(entry: dict[str, Any]) -> None:
    """Persist one poll audit record."""
    session = db_session()
    try:
        log_row = LiveGreeksPollLog(
            trading_date=str(entry["trading_date"]),
            bucket_ts=int(entry["bucket_ts"]),
            underlying=str(entry["underlying"]).upper(),
            exchange=str(entry["exchange"]).upper(),
            expiry=str(entry["expiry"]).upper(),
            expiry_slot=str(entry.get("expiry_slot", "")),
            broker=str(entry.get("broker", "")),
            status=str(entry["status"]),
            row_count=int(entry.get("row_count", 0)),
            rejected_count=int(entry.get("rejected_count", 0)),
            latency_ms=(
                int(entry["latency_ms"]) if entry.get("latency_ms") is not None else None
            ),
            error_message=(
                str(entry["error_message"])[:512] if entry.get("error_message") else None
            ),
        )
        session.add(log_row)
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        db_session.remove()


def get_latest_snapshot(
    underlying: str, exchange: str, expiry: str
) -> tuple[int | None, list[dict[str, Any]]]:
    """Return `(latest_bucket_ts, rows)` for one contract expiry, or `(None, [])`."""
    u = underlying.upper()
    ex = exchange.upper()
    exp = expiry.upper()
    session = db_session()
    try:
        latest_ts = session.execute(
            select(func.max(LiveOptionGreek.bucket_ts)).where(
                LiveOptionGreek.underlying == u,
                LiveOptionGreek.exchange == ex,
                LiveOptionGreek.expiry == exp,
            )
        ).scalar_one_or_none()
        if latest_ts is None:
            return None, []
        rows = (
            session.execute(
                select(LiveOptionGreek)
                .where(
                    LiveOptionGreek.underlying == u,
                    LiveOptionGreek.exchange == ex,
                    LiveOptionGreek.expiry == exp,
                    LiveOptionGreek.bucket_ts == latest_ts,
                )
                .order_by(LiveOptionGreek.strike.asc(), LiveOptionGreek.option_type.asc())
            )
            .scalars()
            .all()
        )
        return int(latest_ts), [row.to_dict() for row in rows]
    finally:
        db_session.remove()


def get_greek_series(
    underlying: str,
    exchange: str,
    expiry: str,
    strike: float,
    days: int = 1,
) -> list[dict[str, Any]]:
    """Return CE & PE Greek history for the latest `days` distinct trading dates."""
    if days < 1:
        raise ValueError("days must be >= 1")
    u = underlying.upper()
    ex = exchange.upper()
    exp = expiry.upper()
    strike_val = float(strike)
    session = db_session()
    try:
        recent_dates = (
            session.execute(
                select(distinct(LiveOptionGreek.trading_date))
                .where(
                    LiveOptionGreek.underlying == u,
                    LiveOptionGreek.exchange == ex,
                    LiveOptionGreek.expiry == exp,
                )
                .order_by(LiveOptionGreek.trading_date.desc())
                .limit(days)
            )
            .scalars()
            .all()
        )
        if not recent_dates:
            return []
        min_date = min(recent_dates)
        rows = (
            session.execute(
                select(LiveOptionGreek)
                .where(
                    LiveOptionGreek.underlying == u,
                    LiveOptionGreek.exchange == ex,
                    LiveOptionGreek.expiry == exp,
                    func.abs(LiveOptionGreek.strike - strike_val) < 1e-6,
                    LiveOptionGreek.trading_date >= min_date,
                )
                .order_by(LiveOptionGreek.bucket_ts.asc(), LiveOptionGreek.option_type.asc())
            )
            .scalars()
            .all()
        )
        return [row.to_dict() for row in rows]
    finally:
        db_session.remove()


def get_recorded_expiries(underlying: str, exchange: str) -> list[dict[str, Any]]:
    """Return expiry coverage summaries for an underlying/exchange."""
    u = underlying.upper()
    ex = exchange.upper()
    session = db_session()
    try:
        stmt = (
            select(
                LiveOptionGreek.expiry,
                func.min(LiveOptionGreek.bucket_ts).label("min_ts"),
                func.max(LiveOptionGreek.bucket_ts).label("max_ts"),
                func.count(distinct(LiveOptionGreek.bucket_ts)).label("bucket_count"),
                func.count(LiveOptionGreek.id).label("row_count"),
            )
            .where(LiveOptionGreek.underlying == u, LiveOptionGreek.exchange == ex)
            .group_by(LiveOptionGreek.expiry)
            .order_by(func.max(LiveOptionGreek.bucket_ts).desc())
        )
        return [
            {
                "expiry": row.expiry,
                "min_ts": int(row.min_ts),
                "max_ts": int(row.max_ts),
                "bucket_count": int(row.bucket_count),
                "row_count": int(row.row_count),
            }
            for row in session.execute(stmt).all()
        ]
    finally:
        db_session.remove()


def _prune_table_by_date(
    session, model, cutoff_date: str, batch_size: int
) -> int:
    """Delete rows older than `cutoff_date` in bounded chunks to avoid long locks."""
    deleted_total = 0
    while True:
        ids = (
            session.execute(
                select(model.id)
                .where(model.trading_date < cutoff_date)
                .order_by(model.id.asc())
                .limit(batch_size)
            )
            .scalars()
            .all()
        )
        if not ids:
            break
        result = session.execute(delete(model).where(model.id.in_(ids)))
        session.commit()
        deleted_total += int(result.rowcount or 0)
    return deleted_total


def prune_old_trading_dates(keep_days: int = 30, batch_size: int = 10_000) -> int:
    """Keep the newest `keep_days` distinct trading dates and prune older rows.

    Using distinct recorded `trading_date` values ensures market holidays and
    weekends never reduce retention below `keep_days` trading sessions.
    """
    if keep_days < 1:
        raise ValueError("keep_days must be >= 1")
    if batch_size < 1:
        raise ValueError("batch_size must be >= 1")

    session = db_session()
    try:
        kept_dates = (
            session.execute(
                select(distinct(LiveOptionGreek.trading_date))
                .order_by(LiveOptionGreek.trading_date.desc())
                .limit(keep_days)
            )
            .scalars()
            .all()
        )
        if len(kept_dates) < keep_days:
            return 0
        cutoff_date = min(kept_dates)
        deleted = _prune_table_by_date(session, LiveOptionGreek, cutoff_date, batch_size)
        deleted += _prune_table_by_date(session, LiveGreeksPollLog, cutoff_date, batch_size)
        if deleted > 0 and engine.dialect.name == "sqlite":
            session.execute(text("PRAGMA wal_checkpoint(PASSIVE)"))
            session.commit()
        return deleted
    except Exception:
        session.rollback()
        raise
    finally:
        db_session.remove()
