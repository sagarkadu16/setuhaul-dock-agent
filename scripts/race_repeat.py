"""Repeat the double-booking race many times, in three modes, and count outcomes.

Usage: uv run python scripts/race_repeat.py [rounds]   (default 50)

  book        N threads call services.booking.book_slot at once
              (BEGIN IMMEDIATE + feasibility re-check + unique index).
  index_only  N threads do a plain BEGIN, retire their own appointment, INSERT. No re-check,
              no IMMEDIATE: only ux_active_appointment_per_slot can stop a double booking.
  contest     N slot requests in one window, then N threads call resolve_slot at once
              (the production path in services/contention.py).

Every round starts from a fresh copy of the scenario in a temp folder (data/app.db untouched).
"""

import os

os.environ["LANGSMITH_TRACING"] = "false"          # @traceable code below: never send traces
os.environ["LANGCHAIN_TRACING_V2"] = "false"
os.environ.pop("LANGSMITH_API_KEY", None)

import sqlite3  # noqa: E402
import sys  # noqa: E402
import tempfile  # noqa: E402
import threading  # noqa: E402
import uuid  # noqa: E402
from collections import Counter  # noqa: E402
from datetime import UTC, datetime, timedelta  # noqa: E402
from pathlib import Path  # noqa: E402

from setuhaul.clock import get_clock  # noqa: E402
from setuhaul.config import get_settings  # noqa: E402
from setuhaul.db import writes  # noqa: E402
from setuhaul.db.connection import open_db  # noqa: E402
from setuhaul.db.scenario import load_scenario  # noqa: E402
from setuhaul.services import contention  # noqa: E402
from setuhaul.services.booking import SlotNotAvailable, book_slot  # noqa: E402

SCENARIO = "two_drivers_one_slot"
SLOT = "SLOT-JAI-019"
# Every shipment in the snapshot that may legally take SLOT (checked by check_slot).
CONTENDERS = [("DRV003", "SHP1003"), ("DRV004", "SHP1004"), ("DRV006", "SHP1006"),
              ("DRV007", "SHP1007"), ("DRV012", "SHP1012"), ("DRV013", "SHP1013"),
              ("DRV003", "SHP1018")]
ACTIVE_ON_SLOT = ("SELECT COUNT(*) FROM appointments WHERE slot_id = ? AND appointment_status "
                  "IN ('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS')")
DOUBLE_BOOKED_SLOTS = """
SELECT slot_id, COUNT(*) AS active
FROM appointments
WHERE appointment_status IN ('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS')
GROUP BY slot_id HAVING COUNT(*) > 1"""


def run_threads(target) -> list[str]:
    barrier = threading.Barrier(len(CONTENDERS), timeout=10)
    out: list[str] = []
    lock = threading.Lock()

    def wrapped(drv: str, sid: str) -> None:
        with open_db() as conn:
            barrier.wait()
            result = target(conn, drv, sid)
        with lock:
            out.append(result)

    threads = [threading.Thread(target=wrapped, args=c) for c in CONTENDERS]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
        if t.is_alive():
            raise SystemExit("a thread hung")
    return out


def mode_book(now: datetime) -> list[str]:
    def attempt(conn, drv, sid):
        try:
            book_slot(conn, drv, sid, SLOT, now)
            return "won"
        except SlotNotAvailable as e:
            return "refused:" + ("index" if "just taken" in str(e) else "recheck")
        except Exception as e:              # noqa: BLE001 - count it, don't hide it
            return f"error:{type(e).__name__}"
    return run_threads(attempt)


def mode_index_only(now: datetime) -> list[str]:
    def attempt(conn, drv, sid):
        try:
            # Deferred BEGIN, and WRITE FIRST (no read before it): a read-then-write deferred
            # transaction fails with SQLITE_BUSY under WAL before reaching the INSERT, which
            # would test the lock, not the index. No feasibility re-check anywhere here.
            conn.execute("BEGIN")
            conn.execute(
                "UPDATE appointments SET appointment_status = 'CANCELLED', is_current = 0, "
                "cancelled_at = ?, updated_at = ? WHERE shipment_id = ? AND is_current = 1 "
                "AND appointment_status IN ('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS')",
                (now.isoformat(), now.isoformat(), sid))
            writes.insert_appointment(conn, f"APT-{uuid.uuid4().hex[:10]}", sid, SLOT, now,
                                      replaces=None)
            conn.execute("COMMIT")
            return "won"
        except sqlite3.IntegrityError as e:
            conn.execute("ROLLBACK")
            return "refused:index" if "appointments.slot_id" in str(e) else f"integrity:{e}"
        except sqlite3.OperationalError as e:
            conn.execute("ROLLBACK")
            return f"busy:{e}"
    return run_threads(attempt)


def mode_contest(now: datetime) -> list[str]:
    t0 = datetime(2026, 8, 4, 4, 10, tzinfo=UTC)
    with open_db() as conn:
        for i, (drv, sid) in enumerate(CONTENDERS):
            contention.submit_request(conn, drv, sid, SLOT, business_now=now,
                                      wall_now=t0 + timedelta(milliseconds=i))
    after = t0 + timedelta(seconds=get_settings().decision_window_seconds + 1)

    def resolver(conn, drv, sid):
        try:
            contention.resolve_slot(conn, SLOT, business_now=now, wall_now=after)
            return "resolver_ok"
        except Exception as e:              # noqa: BLE001
            return f"error:{type(e).__name__}"
    run_threads(resolver)
    with open_db(read_only=True) as conn:
        return [r["status"] for r in conn.execute("SELECT status FROM slot_requests")]


def main() -> None:
    rounds = int(sys.argv[1]) if len(sys.argv) > 1 else 50
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["APP_DB_PATH"] = str(Path(tmp) / "app.db")
        os.environ["CHECKPOINT_DB_PATH"] = str(Path(tmp) / "checkpoints.db")
        get_settings.cache_clear()
        now = get_clock().now()
        print(f"slot={SLOT}  contenders N={len(CONTENDERS)}  rounds={rounds}  business_now={now}")
        for name, mode in (("book", mode_book), ("index_only", mode_index_only),
                           ("contest", mode_contest)):
            passed, totals = 0, Counter()
            for _ in range(rounds):
                load_scenario(SCENARIO)
                outcomes = mode(now)
                totals.update(outcomes)
                with open_db(read_only=True) as conn:
                    active = conn.execute(ACTIVE_ON_SLOT, (SLOT,)).fetchone()[0]
                    doubles = conn.execute(DOUBLE_BOOKED_SLOTS).fetchall()
                winners = outcomes.count("won") + outcomes.count("WON")
                if winners == 1 and active == 1 and not doubles:
                    passed += 1
            print(f"\n[{name}] passed {passed}/{rounds} rounds "
                  f"(exactly 1 winner, 1 active appointment on {SLOT}, no slot with >1 active)")
            print(f"[{name}] outcome totals over all rounds: {dict(sorted(totals.items()))}")
        with open_db(read_only=True) as conn:   # state after the last round
            print(f"\nfinal check after last round:{DOUBLE_BOOKED_SLOTS}")
            rows = conn.execute(DOUBLE_BOOKED_SLOTS).fetchall()
            print(f"rows: {len(rows)}")
            for r in rows:
                print(dict(r))


if __name__ == "__main__":
    main()
