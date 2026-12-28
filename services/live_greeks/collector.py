"""Server-lifetime staggered collector for broker-native live Option Greeks.

Architecture:
- Started once from `app.py` via `start_live_greeks_collector(db_ready=app.db_ready)`.
- Waits for `app.db_ready`, then calls `live_greeks_db.init_db()`.
- Tracks configured underlyings (default `NIFTY:NFO,SENSEX:BFO`), resolving
  Current + Next active option expiries on each IST trading-session rollover.
- Staggers all `(underlying, expiry)` slots evenly across `poll_seconds`
  (4 targets / 60s = 1 broker call every 15s = 0.067 req/s).
- Waits politely when unauthenticated (`waiting_for_auth`) or outside exchange
  session hours / on holidays (`market_closed`).
- Places `AB9019` / unsupported targets (e.g., SENSEX on Angel One) on a
  15-minute cooldown so supported targets (NIFTY) keep recording cleanly with
  zero error spam.
- Uses a non-blocking OS file lock so multi-worker deployments only run one
  collector process, and exits cleanly via `atexit`.
"""

from __future__ import annotations

import atexit
import importlib
import os
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import pytz

from database import live_greeks_db
from database.market_calendar_db import get_effective_session_window
from database.token_db_enhanced import get_distinct_expiries_cached
from services.live_greeks.memory_store import LiveGreeksMemoryStore
from services.live_greeks.memory_store import memory_store as default_memory_store
from services.live_greeks.models import (
    LiveGreeksConfig,
    TargetSpec,
    build_health_state,
    load_config,
)
from services.live_greeks.validator import validate_greek_rows
from utils.broker_backpressure import BrokerBusyError
from utils.logging import get_logger
from utils.session import get_trading_session_date

logger = get_logger(__name__)

_IST = pytz.timezone("Asia/Kolkata")
_AUTH_RETRY_SECONDS = 30.0
_MARKET_CLOSED_WAIT_SECONDS = 30.0
_UNSUPPORTED_BROKER_WAIT_SECONDS = 60.0
_PRUNE_AFTER_HOUR_IST = 15
_PRUNE_AFTER_MINUTE_IST = 40
_MAX_FAILURE_COOLDOWN_SECONDS = 900.0
_BASE_FAILURE_COOLDOWN_SECONDS = 120.0
_FAILURE_THRESHOLD_FOR_COOLDOWN = 3
_LOCK_FILE_PATH = Path("db") / ".live_greeks_collector.lock"


@dataclass(frozen=True)
class PollSlot:
    """One scheduled `(underlying, exchange, expiry, expiry_slot)` target."""

    underlying: str
    exchange: str
    expiry: str
    expiry_slot: str  # "current" or "next"


class _CrossProcessFileLock:
    """Non-blocking cross-process lock supporting Windows and POSIX."""

    def __init__(self, path: Path):
        self._path = path
        self._fh = None

    def acquire(self) -> bool:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            fh = open(self._path, "a+b")
            fh.seek(0, os.SEEK_END)
            if fh.tell() == 0:
                fh.write(b"0")
                fh.flush()
            fh.seek(0)
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            self._fh = fh
            return True
        except OSError:
            if "fh" in locals() and fh is not None:
                try:
                    fh.close()
                except OSError:
                    pass
            return False

    def release(self) -> None:
        if self._fh is None:
            return
        try:
            self._fh.seek(0)
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(self._fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        finally:
            try:
                self._fh.close()
            except OSError:
                pass
            self._fh = None


def _normalize_expiry_code(raw_expiry: str) -> str:
    """Normalize `29-DEC-26` -> `29DEC26`."""
    return (raw_expiry or "").strip().replace("-", "").upper()


def _default_get_active_auth() -> tuple[str | None, str | None]:
    """Return `(broker, decrypted_auth_token)` for the active session, or `(None, None)`."""
    from database.auth_db import Auth, db_session, get_auth_token

    try:
        row = Auth.query.filter_by(is_revoked=False).first()
        if row is None or not row.broker or not row.name:
            return None, None
        token = get_auth_token(row.name)
        if not token:
            return None, None
        return str(row.broker).strip().lower(), str(token)
    except Exception as exc:
        logger.debug(f"LiveGreeksCollector auth check skipped: {exc}")
        return None, None
    finally:
        db_session.remove()


def _default_build_broker_handler(broker: str, auth_token: str) -> Any | None:
    """Import and instantiate `broker.<broker>.api.data.BrokerData`."""
    try:
        module = importlib.import_module(f"broker.{broker}.api.data")
    except ImportError:
        return None
    broker_cls = getattr(module, "BrokerData", None)
    if broker_cls is None:
        return None
    return broker_cls(auth_token)


def _default_resolve_expiries(target: TargetSpec) -> list[str]:
    """Return up to 2 nearest active option expiries in `DDMMMYY` format."""
    raw = get_distinct_expiries_cached(
        exchange=target.exchange,
        underlying=target.underlying,
        instrumenttype="options",
    )
    if not raw:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for exp in raw:
        code = _normalize_expiry_code(exp)
        if code and code not in seen:
            seen.add(code)
            out.append(code)
        if len(out) == 2:
            break
    return out


def _default_is_market_open(now_ist: datetime, exchange: str) -> bool:
    """Check exchange session state via OpenAlgo's market calendar."""
    window = get_effective_session_window(now_ist.date(), exchange)
    if window is None:
        return False
    now_ms = int(now_ist.timestamp() * 1000)
    return int(window["start_ms"]) <= now_ms <= int(window["end_ms"])


class LiveGreeksCollector:
    """Coordinates staggered polling, validation, L1 RAM, and L2 SQLite persistence."""

    def __init__(
        self,
        *,
        config: LiveGreeksConfig | None = None,
        store: LiveGreeksMemoryStore | None = None,
        db_module: Any = live_greeks_db,
        auth_provider=_default_get_active_auth,
        handler_factory=_default_build_broker_handler,
        expiry_resolver=_default_resolve_expiries,
        market_open_checker=_default_is_market_open,
        trading_date_provider=get_trading_session_date,
        now_provider=None,
        clock=time.monotonic,
    ):
        self.config = config or load_config()
        self.store = store or default_memory_store
        self.db = db_module
        self._auth_provider = auth_provider
        self._handler_factory = handler_factory
        self._expiry_resolver = expiry_resolver
        self._market_open_checker = market_open_checker
        self._trading_date_provider = trading_date_provider
        self._now_provider = now_provider or (lambda: datetime.now(_IST))
        self._clock = clock

        self._stop_event = threading.Event()
        self._cycle_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._file_lock = _CrossProcessFileLock(_LOCK_FILE_PATH)

        self._state = "stopped"
        self._active_broker: str | None = None
        self._resolved_trading_date: str | None = None
        self._slots: list[PollSlot] = []
        self._slot_index = 0
        self._last_prune_date: str | None = None
        self._last_poll_ts: int | None = None
        self._cooldowns: dict[tuple[str, str, str], float] = {}
        self._failures: dict[tuple[str, str, str], int] = {}
        self._last_unsupported_log: dict[tuple[str, str], float] = {}
        self._poll_count = 0

    def _set_state(self, state: str, *, broker: str | None = None) -> None:
        with self._state_lock:
            changed = state != self._state or (broker is not None and broker != self._active_broker)
            self._state = state
            if broker is not None:
                self._active_broker = broker
        if changed:
            logger.info(f"LiveGreeksCollector state -> {state}" + (f" (broker={broker})" if broker else ""))

    def refresh_slots_if_needed(self, trading_date: str) -> list[PollSlot]:
        """Re-resolve Current + Next expiries once per IST trading session."""
        with self._state_lock:
            if self._resolved_trading_date == trading_date and self._slots:
                return list(self._slots)

        self.store.ensure_trading_date(trading_date)
        slots: list[PollSlot] = []
        for target in self.config.targets:
            expiries = self._expiry_resolver(target)
            for idx, exp in enumerate(expiries[:2]):
                slot_name = "current" if idx == 0 else "next"
                slots.append(
                    PollSlot(
                        underlying=target.underlying,
                        exchange=target.exchange,
                        expiry=exp,
                        expiry_slot=slot_name,
                    )
                )

        with self._state_lock:
            if self._resolved_trading_date != trading_date:
                self._cooldowns.clear()
                self._failures.clear()
                self._slot_index = 0
            self._resolved_trading_date = trading_date
            self._slots = slots
        if slots:
            logger.info(
                "LiveGreeksCollector resolved slots for "
                f"{trading_date}: {[(s.underlying, s.exchange, s.expiry, s.expiry_slot) for s in slots]}"
            )
        return list(slots)

    def _maybe_prune_daily(self, now_ist: datetime, trading_date: str) -> None:
        if self._last_prune_date == trading_date:
            return
        if (now_ist.hour, now_ist.minute) < (_PRUNE_AFTER_HOUR_IST, _PRUNE_AFTER_MINUTE_IST):
            return
        try:
            deleted = self.db.prune_old_trading_dates(keep_days=self.config.retention_days)
            self._last_prune_date = trading_date
            if deleted > 0:
                logger.info(f"LiveGreeksCollector pruned {deleted} expired rows")
        except Exception as exc:
            logger.warning(f"LiveGreeksCollector daily prune failed: {exc}")

    def _record_outcome(
        self,
        slot: PollSlot,
        *,
        trading_date: str,
        bucket_ts: int,
        broker: str,
        status: str,
        row_count: int = 0,
        rejected_count: int = 0,
        latency_ms: int | None = None,
        error_message: str | None = None,
        issues: list[str] | None = None,
    ) -> dict[str, Any]:
        health = build_health_state(
            status=status,
            row_count=row_count,
            rejected_count=rejected_count,
            message=error_message,
            issues=issues,
        )
        health["bucket_ts"] = int(bucket_ts)
        health["last_poll_ts"] = int(bucket_ts)
        health["expiry_slot"] = slot.expiry_slot
        health["broker"] = broker
        health["latency_ms"] = latency_ms
        try:
            self.db.record_poll_log(
                {
                    "trading_date": trading_date,
                    "bucket_ts": bucket_ts,
                    "underlying": slot.underlying,
                    "exchange": slot.exchange,
                    "expiry": slot.expiry,
                    "expiry_slot": slot.expiry_slot,
                    "broker": broker,
                    "status": status,
                    "row_count": row_count,
                    "rejected_count": rejected_count,
                    "latency_ms": latency_ms,
                    "error_message": error_message,
                }
            )
        except Exception as exc:
            logger.warning(f"LiveGreeksCollector failed to write poll log: {exc}")
        return health

    def _poll_slot(self, slot: PollSlot, handler: Any, broker: str, now_ist: datetime) -> dict[str, Any]:
        key = (slot.underlying, slot.exchange, slot.expiry)
        mono_now = self._clock()
        with self._state_lock:
            cooldown_until = self._cooldowns.get(key, 0.0)
        if mono_now < cooldown_until:
            return {"status": "cooldown", "remaining_sec": round(cooldown_until - mono_now, 1)}

        trading_date = self._trading_date_provider()
        fetched_at = int(now_ist.timestamp())
        bucket_ts = (fetched_at // 60) * 60
        t0 = self._clock()

        try:
            response = handler.get_live_option_greeks(
                slot.underlying, slot.exchange, slot.expiry
            )
        except BrokerBusyError as exc:
            health = self._record_outcome(
                slot,
                trading_date=trading_date,
                bucket_ts=bucket_ts,
                broker=broker,
                status="rate_limited",
                error_message=str(exc),
            )
            self.store.put_health(
                underlying=slot.underlying, exchange=slot.exchange, expiry=slot.expiry, health=health
            )
            return health
        except Exception as exc:
            response = {"status": "error", "rows": [], "code": "EXCEPTION", "message": str(exc)}

        latency_ms = int((self._clock() - t0) * 1000)
        resp_status = str(response.get("status") or "error")
        resp_code = str(response.get("code") or "")
        resp_msg = str(response.get("message") or "")

        if resp_status == "unsupported":
            with self._state_lock:
                self._cooldowns[key] = self._clock() + self.config.unsupported_cooldown_sec
                self._failures.pop(key, None)
            log_key = (broker, slot.underlying)
            last_logged = self._last_unsupported_log.get(log_key)
            if (
                last_logged is None
                or self._clock() - last_logged > self.config.unsupported_cooldown_sec
            ):
                self._last_unsupported_log[log_key] = self._clock()
                logger.info(
                    f"LiveGreeksCollector: {broker} does not serve live Greeks for "
                    f"{slot.underlying} ({slot.exchange}) [{resp_code}: {resp_msg}]; "
                    f"cooling down {self.config.unsupported_cooldown_sec}s"
                )
            health = self._record_outcome(
                slot,
                trading_date=trading_date,
                bucket_ts=bucket_ts,
                broker=broker,
                status="unsupported_on_broker",
                latency_ms=latency_ms,
                error_message=f"{resp_code}: {resp_msg}".strip(": "),
            )
            self.store.put_health(
                underlying=slot.underlying, exchange=slot.exchange, expiry=slot.expiry, health=health
            )
            return health

        if resp_status in ("rate_limited", "auth_error", "error"):
            with self._state_lock:
                fail_count = self._failures.get(key, 0) + 1
                self._failures[key] = fail_count
                if fail_count >= _FAILURE_THRESHOLD_FOR_COOLDOWN:
                    shift = min(fail_count - _FAILURE_THRESHOLD_FOR_COOLDOWN, 3)
                    backoff = min(
                        _BASE_FAILURE_COOLDOWN_SECONDS * (2**shift),
                        _MAX_FAILURE_COOLDOWN_SECONDS,
                    )
                    self._cooldowns[key] = self._clock() + backoff
            health = self._record_outcome(
                slot,
                trading_date=trading_date,
                bucket_ts=bucket_ts,
                broker=broker,
                status=resp_status,
                latency_ms=latency_ms,
                error_message=resp_msg or resp_code or resp_status,
            )
            self.store.put_health(
                underlying=slot.underlying, exchange=slot.exchange, expiry=slot.expiry, health=health
            )
            return health

        valid_rows, rejected_count, val_health = validate_greek_rows(
            response.get("rows") or [],
            underlying=slot.underlying,
            exchange=slot.exchange,
            expiry=slot.expiry,
            broker=broker,
            trading_date=trading_date,
            bucket_ts=bucket_ts,
            fetched_at=fetched_at,
        )

        if valid_rows:
            try:
                self.db.upsert_greek_snapshot(valid_rows)
            except Exception as exc:
                logger.warning(
                    f"LiveGreeksCollector DB write failed for {slot.underlying} {slot.expiry}: {exc}"
                )
                val_health["status"] = "error"
                val_health["message"] = f"DB write failed: {exc}"
                self.store.put_health(
                    underlying=slot.underlying,
                    exchange=slot.exchange,
                    expiry=slot.expiry,
                    health=val_health,
                )
                return val_health

            with self._state_lock:
                self._failures.pop(key, None)
                self._cooldowns.pop(key, None)
                self._last_poll_ts = fetched_at
                self._poll_count += 1

            health = self._record_outcome(
                slot,
                trading_date=trading_date,
                bucket_ts=bucket_ts,
                broker=broker,
                status=val_health["status"],
                row_count=len(valid_rows),
                rejected_count=rejected_count,
                latency_ms=latency_ms,
                error_message=val_health.get("message"),
                issues=val_health.get("issues"),
            )
            self.store.put_snapshot(
                underlying=slot.underlying,
                exchange=slot.exchange,
                expiry=slot.expiry,
                trading_date=trading_date,
                bucket_ts=bucket_ts,
                rows=valid_rows,
                health=health,
            )
            return health

        health = self._record_outcome(
            slot,
            trading_date=trading_date,
            bucket_ts=bucket_ts,
            broker=broker,
            status=val_health["status"],
            row_count=0,
            rejected_count=rejected_count,
            latency_ms=latency_ms,
            error_message=val_health.get("message"),
            issues=val_health.get("issues"),
        )
        self.store.put_health(
            underlying=slot.underlying, exchange=slot.exchange, expiry=slot.expiry, health=health
        )
        return health

    def run_step(self) -> float:
        """Execute one staggered step and return recommended wait seconds."""
        if not self._cycle_lock.acquire(blocking=False):
            return 5.0
        try:
            now_ist = self._now_provider()
            trading_date = self._trading_date_provider()

            broker, auth_token = self._auth_provider()
            if not broker or not auth_token:
                self._set_state("waiting_for_auth")
                self._maybe_prune_daily(now_ist, trading_date)
                return _AUTH_RETRY_SECONDS

            handler = self._handler_factory(broker, auth_token)
            if handler is None or not callable(getattr(handler, "get_live_option_greeks", None)):
                self._set_state("unsupported_broker", broker=broker)
                self._maybe_prune_daily(now_ist, trading_date)
                return _UNSUPPORTED_BROKER_WAIT_SECONDS

            slots = self.refresh_slots_if_needed(trading_date)
            if not slots:
                self._set_state("no_expiries", broker=broker)
                return _MARKET_CLOSED_WAIT_SECONDS

            open_slots = [s for s in slots if self._market_open_checker(now_ist, s.exchange)]
            if not open_slots:
                self._set_state("market_closed", broker=broker)
                self._maybe_prune_daily(now_ist, trading_date)
                return _MARKET_CLOSED_WAIT_SECONDS

            self._set_state("running", broker=broker)
            with self._state_lock:
                slot = open_slots[self._slot_index % len(open_slots)]
                self._slot_index = (self._slot_index + 1) % len(open_slots)
            spacing = max(2.0, float(self.config.poll_seconds) / float(len(open_slots)))
            self._poll_slot(slot, handler, broker, now_ist)
            return spacing
        except Exception as exc:
            logger.exception(f"LiveGreeksCollector step error: {exc}")
            self._set_state("error")
            return _AUTH_RETRY_SECONDS
        finally:
            self._cycle_lock.release()

    def _loop(self, db_ready: threading.Event | None) -> None:
        if db_ready is not None:
            while not self._stop_event.is_set() and not db_ready.wait(timeout=0.5):
                continue
        if self._stop_event.is_set():
            return
        try:
            self.db.init_db()
        except Exception as exc:
            logger.exception(f"LiveGreeksCollector failed to initialize DB: {exc}")
            self._set_state("error")
            return

        while not self._stop_event.is_set():
            wait_sec = self.run_step()
            self._stop_event.wait(timeout=wait_sec)

    def start(self, db_ready: threading.Event | None = None, *, use_file_lock: bool = True) -> bool:
        """Start the collector daemon idempotently."""
        if not self.config.enabled:
            logger.info("LiveGreeksCollector disabled via LIVE_GREEKS_COLLECTOR=FALSE")
            self._set_state("disabled")
            return False
        with self._state_lock:
            if self._thread is not None and self._thread.is_alive():
                return False
            if use_file_lock and not self._file_lock.acquire():
                logger.info("LiveGreeksCollector lock held by another worker; skipping duplicate start")
                self._set_state("standby")
                return False
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._loop,
                args=(db_ready,),
                name="LiveGreeksCollector",
                daemon=True,
            )
            self._thread.start()
            return True

    def stop(self, timeout: float = 3.0) -> None:
        """Signal the collector to exit cleanly and wait up to `timeout` seconds."""
        self._stop_event.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout)
        self._thread = None
        self._file_lock.release()
        self._set_state("stopped")

    def get_status(self) -> dict[str, Any]:
        """Return diagnostic status snapshot for API and UI health badges."""
        with self._state_lock:
            state = self._state
            active_broker = self._active_broker
            trading_date = self._resolved_trading_date
            slots = [
                {
                    "underlying": s.underlying,
                    "exchange": s.exchange,
                    "expiry": s.expiry,
                    "expiry_slot": s.expiry_slot,
                    "cooldown_sec": max(
                        0.0,
                        round(
                            self._cooldowns.get((s.underlying, s.exchange, s.expiry), 0.0)
                            - self._clock(),
                            1,
                        ),
                    ),
                }
                for s in self._slots
            ]
            last_poll_ts = self._last_poll_ts
            poll_count = self._poll_count

        health_map = self.store.get_all_health()
        for item in slots:
            key = (item["underlying"], item["exchange"], item["expiry"])
            item["health"] = health_map.get(key)

        return {
            "enabled": self.config.enabled,
            "state": state,
            "broker": active_broker,
            "trading_date": trading_date,
            "poll_seconds": self.config.poll_seconds,
            "retention_days": self.config.retention_days,
            "last_poll_ts": last_poll_ts,
            "poll_count": poll_count,
            "targets": [
                {"underlying": t.underlying, "exchange": t.exchange} for t in self.config.targets
            ],
            "slots": slots,
        }


_collector_singleton: LiveGreeksCollector | None = None
_singleton_lock = threading.Lock()
_atexit_registered = False


def get_live_greeks_collector() -> LiveGreeksCollector:
    """Return the process-wide collector singleton."""
    global _collector_singleton
    with _singleton_lock:
        if _collector_singleton is None:
            _collector_singleton = LiveGreeksCollector()
        return _collector_singleton


def _is_reloader_parent() -> bool:
    """True when running in Flask's outer debug reloader parent process."""
    debug = os.getenv("FLASK_DEBUG", "").strip().lower() in ("1", "true", "yes")
    return debug and os.getenv("WERKZEUG_RUN_MAIN") != "true"


def start_live_greeks_collector(db_ready: threading.Event | None = None) -> bool:
    """Start the process-wide Live Broker Option Greeks collector once."""
    global _atexit_registered
    if _is_reloader_parent():
        logger.debug("Skipping LiveGreeksCollector in Flask reloader parent process")
        return False
    collector = get_live_greeks_collector()
    started = collector.start(db_ready=db_ready)
    if started:
        with _singleton_lock:
            if not _atexit_registered:
                atexit.register(stop_live_greeks_collector)
                _atexit_registered = True
    return started


def stop_live_greeks_collector() -> None:
    """Stop the process-wide collector gracefully on shutdown."""
    global _collector_singleton
    with _singleton_lock:
        collector = _collector_singleton
    if collector is not None:
        collector.stop()
