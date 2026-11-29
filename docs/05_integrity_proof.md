# 05 — Integrity Proof: no double-booking

**What is proven:** however many drivers try to take the same dock slot at the same moment, at
most one active appointment ever exists on that slot.

Raw evidence: [evidence/pytest_output.txt](evidence/pytest_output.txt) and
[evidence/race_repeat_output.txt](evidence/race_repeat_output.txt).

## How slots are allocated (context)

Allocation is a **contest window**, not first-come-first-served. Requests for a slot collect for
`decision_window_seconds` (10 s). Then `resolve_slot`
([contention.py:66-78](../src/setuhaul/services/contention.py#L66-L78)) ranks them by the priority
policy and books the winner through `book_slot_in_tx`. Any number of processes may call
`resolve_slot`. The first one after the window closes decides, and later callers find nothing
PENDING. Every path that writes an appointment goes through the two layers below.

## Two layers of protection

**Layer 1: re-check under the write lock.** `immediate_transaction()` runs `BEGIN IMMEDIATE`
([connection.py:54-68](../src/setuhaul/db/connection.py#L54-L68)), which takes SQLite's write lock
*before* any read. Inside it, `book_slot_in_tx` re-reads the shipment, its current appointment and
the slot, and re-runs the same six feasibility rules the driver was shown
([booking.py:55-84](../src/setuhaul/services/booking.py#L55-L84)). A second writer waits
(`busy_timeout = 5000 ms`). When it gets the lock, it sees the first booking and is refused with
`slot is occupied`.

**Layer 2: partial unique indexes (seed schema, [setuhaul_schema_and_seed.sql:548-553](../data/seed/setuhaul_schema_and_seed.sql#L548-L553)).**

```sql
CREATE UNIQUE INDEX ux_active_appointment_per_slot
ON appointments(slot_id)
WHERE appointment_status IN ('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS');
CREATE UNIQUE INDEX ux_current_active_appointment_per_shipment
ON appointments(shipment_id)
WHERE is_current = 1
  AND appointment_status IN ('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS');
```

If layer 1 ever misses (a bug, or a write path that skips it), the INSERT fails with
`IntegrityError`. `book_slot_in_tx` turns that into `SlotNotAvailable("just taken by another
booking")` ([booking.py:78-80](../src/setuhaul/services/booking.py#L78-L80)).

The contest adds its own guards ([app_schema.sql](../src/setuhaul/db/app_schema.sql)):
`ux_pending_request_per_shipment` (one PENDING request per shipment), `UNIQUE(request_seq)` on
`notifications` (each decision is announced once), and `UPDATE … WHERE status = 'PENDING'` in
`decide_request` (a request is decided once).

## Test source — [tests/test_booking_concurrency.py](../tests/test_booking_concurrency.py)

```python
"""Integrity proof: two drivers book the same slot at the same instant. Exactly one wins."""

import threading

import pytest

from setuhaul.clock import get_clock
from setuhaul.config import get_settings
from setuhaul.db.connection import open_db
from setuhaul.db.scenario import load_scenario
from setuhaul.services.booking import SlotNotAvailable, book_slot

SCENARIO = "two_drivers_one_slot"
SLOT = "SLOT-JAI-019"
CONTENDERS = [("DRV006", "SHP1006"), ("DRV012", "SHP1012")]
ROUNDS = 20


@pytest.fixture
def scenario_db(tmp_path, monkeypatch):
    """A fresh scenario DB in a temp folder, so tests never touch data/app.db."""
    monkeypatch.setenv("APP_DB_PATH", str(tmp_path / "app.db"))
    monkeypatch.setenv("CHECKPOINT_DB_PATH", str(tmp_path / "checkpoints.db"))
    get_settings.cache_clear()          # re-read settings with the temp paths
    load_scenario(SCENARIO)
    yield
    get_settings.cache_clear()          # next test sees the real settings again


@pytest.mark.parametrize("round_no", range(ROUNDS))
def test_simultaneous_bookings_exactly_one_wins(scenario_db, round_no):
    now = get_clock().now()
    start = threading.Barrier(len(CONTENDERS), timeout=5)
    outcomes: list[str] = []

    def attempt(driver_id: str, shipment_id: str) -> None:
        with open_db() as conn:
            start.wait()
            try:
                book_slot(conn, driver_id, shipment_id, SLOT, now)
                outcomes.append(f"won:{shipment_id}")
            except SlotNotAvailable:
                outcomes.append(f"refused:{shipment_id}")
            except Exception as exc:
                outcomes.append(f"error: {exc!r}")

    threads = [threading.Thread(target=attempt, args=c) for c in CONTENDERS]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
        assert not t.is_alive(), "a booking thread hung"

    winners = [o.removeprefix("won:") for o in outcomes if o.startswith("won:")]
    refused = [o for o in outcomes if o.startswith("refused:")]
    assert len(winners) == 1 and len(refused) == 1, outcomes


    with open_db(read_only=True) as conn:
        rows = conn.execute(
            "SELECT shipment_id FROM appointments WHERE slot_id = ? AND is_current = 1 "
            "AND appointment_status IN ('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS')",
            (SLOT,),
        ).fetchall()
    assert [r["shipment_id"] for r in rows] == winners
    print(f"round {round_no:2}: {winners[0]} got {SLOT}")
```

The repeat script [`scripts/race_repeat.py`](../scripts/race_repeat.py) widens this to N = 7
contenders: every shipment in the snapshot that can legally take SLOT-JAI-019 (SHP1003, 1004,
1006, 1007, 1012, 1013, 1018). It runs three modes, each on a fresh scenario copy per round.

| Mode | What each thread does | What it isolates |
|---|---|---|
| `book` | `book_slot()`: BEGIN IMMEDIATE + re-check + index | The production booking path |
| `index_only` | Plain `BEGIN`, retire own appointment by UPDATE, INSERT. **No re-check, no IMMEDIATE.** | The partial unique index alone |
| `contest` | 7 requests in one window, then 7 threads call `resolve_slot` at once | The contest path in contention.py |

## How to run

```bash
uv run pytest tests/test_booking_concurrency.py -v     # 20 rounds, 2 contenders
uv run python scripts/race_repeat.py 50                # 50 rounds x 3 modes, 7 contenders
```

## Actual results

**pytest** (part of the full suite run, `259 passed in 2.46s`): all 20 rounds of
`test_simultaneous_bookings_exactly_one_wins[0..19]` PASSED.

**race_repeat.py, 50 rounds, N = 7** (verbatim):

```
[book] passed 50/50 rounds (exactly 1 winner, 1 active appointment on SLOT-JAI-019, no slot with >1 active)
[book] outcome totals over all rounds: {'refused:recheck': 300, 'won': 50}

[index_only] passed 50/50 rounds (exactly 1 winner, 1 active appointment on SLOT-JAI-019, no slot with >1 active)
[index_only] outcome totals over all rounds: {'refused:index': 300, 'won': 50}

[contest] passed 50/50 rounds (exactly 1 winner, 1 active appointment on SLOT-JAI-019, no slot with >1 active)
[contest] outcome totals over all rounds: {'LOST': 300, 'WON': 50}
```

| Mode | Requests | Held (won) | Conflicts | Refused by |
|---|---|---|---|---|
| book | 350 | 50 (1 per round) | 300 (6 per round) | Layer 1 re-check, all 300 |
| index_only | 350 | 50 | 300 | Unique index, all 300 (`UNIQUE constraint failed: appointments.slot_id`) |
| contest | 350 | 50 WON | 300 LOST | Ranking (one decision per window) |

In `book` mode the index never fired: the re-check caught every conflict first. In `index_only`
mode the index caught every one with no help. Each layer is enough on its own.

**A note on the index-only run.** My first version opened a deferred transaction that *read*
before writing. Under WAL, 298 of 300 losers then failed with `database is locked` before
reaching the INSERT. That tested the lock, not the index, so I changed the script to write
first. The run above is the corrected one. SQLite allows one writer at a time in any mode, so
"index only" here means *no re-check*, not *no serialisation*.

## Final query: no slot has more than one active appointment

Run on the database left by the last round:

```sql
SELECT slot_id, COUNT(*) AS active
FROM appointments
WHERE appointment_status IN ('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS')
GROUP BY slot_id HAVING COUNT(*) > 1
```

```
rows: 0
```

The same query runs after **every** round inside the script, and it is part of each round's pass
condition.

## Limits of this proof

- SQLite in one file, threads in one process. With several app servers on separate databases,
  or on Postgres, layer 1 becomes `SELECT … FOR UPDATE` or serializable isolation. The partial
  unique index works the same in Postgres.
- It proves *at most one* active appointment per slot. It does not prove the booked truck can
  still make the slot: an existing booking is not re-checked when its ETA changes (audit A05).
