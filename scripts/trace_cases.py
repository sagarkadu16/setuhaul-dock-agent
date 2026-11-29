"""Replay the decision-register cases through the real tools and services (no LLM, no network).

Usage: uv run python scripts/trace_cases.py > docs/evidence/trace_cases.txt

Works on a throwaway copy of the two_drivers_one_slot scenario in a temp folder, so
data/app.db is never touched. Business time = the scenario clock (09:40). Wall time (the
contest window) is passed explicitly, so the window "passes" without sleeping.
"""

import os

# Never send traces from a documentation run: these calls are @traceable.
os.environ["LANGSMITH_TRACING"] = "false"
os.environ["LANGCHAIN_TRACING_V2"] = "false"
os.environ.pop("LANGSMITH_API_KEY", None)

import json  # noqa: E402
import tempfile  # noqa: E402
from datetime import UTC, datetime, timedelta  # noqa: E402
from pathlib import Path  # noqa: E402

from setuhaul.clock import FixedClock, get_clock  # noqa: E402
from setuhaul.config import get_settings  # noqa: E402
from setuhaul.db import queries  # noqa: E402
from setuhaul.db.connection import connect  # noqa: E402
from setuhaul.db.scenario import load_scenario  # noqa: E402
from setuhaul.services import chat, contention  # noqa: E402
from setuhaul.services.booking import BookingError, book_slot  # noqa: E402
from setuhaul.services.slots import check_slots  # noqa: E402
from setuhaul.tools import driver_tools as dt  # noqa: E402
from setuhaul.tools.context import ToolContext  # noqa: E402

SCENARIO = "two_drivers_one_slot"
CONTESTED = "SLOT-JAI-019"
WALL_T0 = datetime(2026, 8, 4, 4, 10, tzinfo=UTC)   # any fixed UTC instant


def h(title: str) -> None:
    print(f"\n{'=' * 78}\n{title}\n{'=' * 78}")


def show(label: str, value) -> None:
    print(f"--- {label}")
    print(json.dumps(value, indent=2, default=str) if not isinstance(value, str) else value)


def rows(conn, sql: str, *args) -> None:
    print(f"--- SQL: {' '.join(sql.split())}")
    cur = conn.execute(sql, args)
    cols = [d[0] for d in cur.description]
    print(" | ".join(cols))
    for r in cur.fetchall():
        print(" | ".join("NULL" if v is None else str(v) for v in r))


def fresh(tmp: Path):
    load_scenario(SCENARIO)
    return connect()


def ctx(conn, driver_id: str, wall: datetime, thread_id: str | None = None) -> ToolContext:
    return ToolContext(conn, driver_id, get_clock(), FixedClock(wall), thread_id=thread_id)


def d2_identity(conn) -> None:
    h("D2  Linking a message to driver / shipment / appointment (DRV004, DRV007)")
    rows(conn, "SELECT thread_id, driver_id, shipment_id, thread_intent FROM chat_threads "
               "WHERE thread_id = 'THR010'")
    rows(conn, "SELECT shipment_id, driver_id, current_status FROM shipments "
               "WHERE driver_id IN ('DRV004','DRV007') ORDER BY driver_id, shipment_id")
    for drv in ("DRV004", "DRV007"):
        show(f"my_shipment_status(driver={drv}, shipment_id=None)",
             dt.my_shipment_status(ctx(conn, drv, WALL_T0)))
    show("my_shipment_status(driver=DRV004, shipment_id='SHP1004')  # after the driver picks",
         dt.my_shipment_status(ctx(conn, "DRV004", WALL_T0), "SHP1004"))
    show("my_shipment_status(driver=DRV004, shipment_id='SHP1006')  # someone else's",
         dt.my_shipment_status(ctx(conn, "DRV004", WALL_T0), "SHP1006"))


def d3_eta(conn) -> None:
    h("D3  Revised ETA: source and confidence (queries.latest_eta, as_of = business now)")
    for sid in ("SHP1006", "SHP1013", "SHP1015"):
        rows(conn, "SELECT eta_update_id, declared_eta_ts, confidence_code, created_at "
                   "FROM eta_updates WHERE shipment_id = ? ORDER BY created_at", sid)
        e = queries.latest_eta(conn, sid, get_clock().now())
        show(f"latest_eta({sid})", {
            "effective_eta_ts": e.effective_eta_ts, "eta_source": e.eta_source,
            "eta_confidence": e.eta_confidence, "business_now": get_clock().now()})
    later = datetime.fromisoformat("2026-08-04T16:30:00+05:30")
    e = queries.latest_eta(conn, "SHP1015", later)
    show("latest_eta(SHP1015) as_of 16:30", {
        "effective_eta_ts": e.effective_eta_ts, "eta_source": e.eta_source,
        "eta_confidence": e.eta_confidence})

    h("D3  Driver states a new time in chat: record_eta tool (confidence set by Python)")
    cases = [("DRV012", "reaching at 11:45", {"arrival_time": "11:45"}),
             ("DRV013", "I am late by one hour.", {"delay_minutes": 60}),
             ("DRV001", "around 12:45, between 12:30 and 13:00",
              {"arrival_time": "12:45", "shipment_id": "SHP1017"})]
    for drv, text, args in cases:
        thread = chat.start_thread(conn, drv, WALL_T0)
        chat.record_driver_message(conn, drv, thread, text, f"d3-{drv}", WALL_T0)
        show(f"driver {drv} said {text!r} -> record_eta({args})",
             dt.record_eta(ctx(conn, drv, WALL_T0, thread_id=thread), **args))
    rows(conn, "SELECT eta_update_id, shipment_id, source_type, declared_eta_ts, "
               "confidence_code, created_at FROM eta_updates WHERE eta_update_id LIKE 'ETA-%'")


def d4_feasibility(conn) -> None:
    h("D4  Feasibility per slot (services.slots.check_slots), horizon = ETA + 8 h")
    now = get_clock().now()
    for sid in ("SHP1010", "SHP1015", "SHP1016"):
        s = queries.get_shipment(conn, sid)
        e = queries.latest_eta(conn, sid, get_clock().now())
        print(f"\n### {sid}: {s.load_weight_kg} kg, needs {s.required_dock_type}, "
              f"reefer={s.temperature_control_required}, unload {s.expected_unload_min} min, "
              f"ETA {e.effective_eta_ts:%H:%M}")
        for c in check_slots(conn, s, e.effective_eta_ts, now):
            v = c.slot
            verdict = "FEASIBLE" if c.feasible else "rejected: " + "; ".join(c.reasons)
            print(f"{v.slot_id:13} {v.dock_code} {v.slot_start_ts:%H:%M}-{v.slot_end_ts:%H:%M} "
                  f"{v.availability_status:9} {verdict}")


def d5_d7_contest(conn) -> None:
    h(f"D5/D6/D7  Five trucks request {CONTESTED} (D2 12:00-13:00) in one window")
    window = get_settings().decision_window_seconds
    print(f"decision_window_seconds = {window}")
    rows(conn, "SELECT slot_id, dock_code, slot_start_ts, availability_status "
               "FROM v_slot_availability WHERE slot_id = ?", CONTESTED)
    contenders = [("DRV006", "SHP1006"), ("DRV012", "SHP1012"), ("DRV013", "SHP1013"),
                  ("DRV014", "SHP1014"), ("DRV009", "SHP1009")]
    for i, (drv, sid) in enumerate(contenders):
        wall = WALL_T0 + timedelta(seconds=i)        # one second apart, all inside the window
        show(f"t0+{i}s request_slot({CONTESTED}) driver={drv} shipment={sid}",
             dt.request_slot(ctx(conn, drv, wall), CONTESTED, sid))

    h("D5  While the window is open: is the slot still 'available' to others?")
    show("slot_options(driver=DRV012) inside the window",
         dt.slot_options(ctx(conn, "DRV012", WALL_T0 + timedelta(seconds=5))))
    rows(conn, "SELECT request_seq, shipment_id, status, requested_at, decide_after "
               "FROM slot_requests ORDER BY request_seq")
    contention.resolve_slot(conn, CONTESTED, business_now=get_clock().now(),
                            wall_now=WALL_T0 + timedelta(seconds=5))
    print("resolve_slot() at t0+5s (window open) -> nothing decided:")
    rows(conn, "SELECT request_seq, status FROM slot_requests ORDER BY request_seq")

    h("D7  Window closes: resolve_slot() ranks and decides")
    after = WALL_T0 + timedelta(seconds=window + 1)
    contention.resolve_slot(conn, CONTESTED, business_now=get_clock().now(), wall_now=after)
    rows(conn, "SELECT r.request_seq, r.shipment_id, s.priority_code, r.status, "
               "r.offered_slot_id, r.decision_note FROM slot_requests r "
               "JOIN shipments s ON s.shipment_id = r.shipment_id ORDER BY r.request_seq")
    rows(conn, "SELECT driver_id, request_seq, kind, message_text FROM notifications "
               "ORDER BY notification_id")
    rows(conn, "SELECT appointment_id, shipment_id, slot_id, appointment_status, is_current, "
               "booking_source FROM appointments WHERE slot_id = ?", CONTESTED)

    h("D7  The two CRITICAL trucks that could not enter the contest: what they get instead")
    for drv, sid in (("DRV009", "SHP1009"), ("DRV014", "SHP1014")):
        show(f"slot_options(driver={drv}, shipment={sid})",
             dt.slot_options(ctx(conn, drv, after), sid))

    h("D9  Cancellation: SHP1006's old appointment after it won 12:00")
    rows(conn, "SELECT appointment_id, slot_id, appointment_status, is_current, "
               "cancellation_reason FROM appointments WHERE shipment_id = 'SHP1006'")
    old = conn.execute("SELECT slot_id FROM appointments WHERE appointment_id = 'APT1006'").fetchone()
    rows(conn, "SELECT slot_id, dock_code, slot_start_ts, availability_status "
               "FROM v_slot_availability WHERE slot_id = ?", old["slot_id"])

    h("D9  Stale option: DRV012 asks again for the slot that was just given away")
    show(f"request_slot({CONTESTED}) driver=DRV012 after the decision",
         dt.request_slot(ctx(conn, "DRV012", after + timedelta(seconds=1)), CONTESTED, "SHP1012"))

    h("D9  Retries: same request twice, resolve twice, book twice")
    offered = conn.execute("SELECT offered_slot_id FROM slot_requests WHERE shipment_id = "
                           "'SHP1013' AND status IN ('LOST','FAILED')").fetchone()[0]
    t = after + timedelta(seconds=10)
    a = dt.request_slot(ctx(conn, "DRV013", t), offered, "SHP1013")
    b = dt.request_slot(ctx(conn, "DRV013", t + timedelta(seconds=1)), offered, "SHP1013")
    show("first request_slot", a)
    show("same request_slot again (retry)", b)
    rows(conn, "SELECT request_seq, shipment_id, slot_id, status FROM slot_requests "
               "WHERE shipment_id = 'SHP1013' ORDER BY request_seq")
    n0 = conn.execute("SELECT COUNT(*) FROM notifications").fetchone()[0]
    for _ in range(2):
        contention.resolve_slot(conn, CONTESTED, business_now=get_clock().now(),
                                wall_now=t + timedelta(seconds=60))
    n1 = conn.execute("SELECT COUNT(*) FROM notifications").fetchone()[0]
    print(f"resolve_slot({CONTESTED}) called twice more: notifications {n0} -> {n1}")
    appt1 = book_slot(conn, "DRV006", "SHP1006", CONTESTED, get_clock().now())
    print(f"book_slot(SHP1006, {CONTESTED}) again -> returns existing {appt1.appointment_id} "
          f"(retry, nothing written)")


def d9_duplicate_messages(conn) -> None:
    h("D9  Duplicate driver message: seed THR001 (wa-9001) and THR009 (wa-9009)")
    rows(conn, "SELECT chat_message_id, thread_id, external_message_id, is_duplicate, "
               "message_text FROM chat_messages WHERE chat_message_id IN ('MSG001','MSG015')")
    text = "Traffic after Shahpura. Reaching around 11:20. Any slot after 12?"
    t = WALL_T0
    r1 = chat.record_driver_message(conn, "DRV006", "THR001", text, "wa-9001-replay", t)
    r2 = chat.record_driver_message(conn, "DRV006", "THR001", text, "wa-9001-replay", t)
    r3 = chat.record_driver_message(conn, "DRV006", "THR009", text, "wa-9009-replay", t)
    print(f"record_driver_message(THR001, ext=wa-9001-replay)        -> is_retry={r1.is_retry}")
    print(f"record_driver_message(THR001, ext=wa-9001-replay) again  -> is_retry={r2.is_retry}")
    print(f"record_driver_message(THR009, ext=wa-9009-replay, same text) -> is_retry={r3.is_retry}")
    print("(ids get a '-replay' suffix because MSG001/MSG015 already hold wa-9001/wa-9009)")


def d10_no_feasible(conn) -> None:
    h("D10  No feasible slot: SHP1015 (reefer, ETA 18:30, D5 maintenance 18:00-22:00)")
    c = ctx(conn, "DRV015", WALL_T0, thread_id="THR005")
    show("slot_options(driver=DRV015)", dt.slot_options(c))
    show("slot_options(driver=DRV015) again", dt.slot_options(c))
    rows(conn, "SELECT escalation_id, driver_id, thread_id, shipment_id, level, category, "
               "severity, status, dedupe_key, summary FROM escalations")
    show("request_slot(SLOT-JAI-061) driver=DRV015 while the hand-off is open",
         dt.request_slot(c, "SLOT-JAI-061"))


def d11_refusals(conn) -> None:
    h("D11  Preferred slot not granted: refusal at request time")
    c = ctx(conn, "DRV012", WALL_T0)
    show("request_slot(SLOT-JAI-001) driver=DRV012  # D1 08:00, before ETA",
         dt.request_slot(c, "SLOT-JAI-001"))
    show("request_slot(SLOT-JAI-061) driver=DRV012  # reefer dock D5",
         dt.request_slot(c, "SLOT-JAI-061"))
    show("request_slot(SLOT-JAI-047) driver=DRV012  # blocked by the scenario",
         dt.request_slot(c, "SLOT-JAI-047"))


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["APP_DB_PATH"] = str(Path(tmp) / "app.db")
        os.environ["CHECKPOINT_DB_PATH"] = str(Path(tmp) / "checkpoints.db")
        get_settings.cache_clear()
        print(f"scenario={SCENARIO}  business_now={get_clock().now()}  wall_t0={WALL_T0}")
        for step in (d2_identity, d3_eta, d4_feasibility, d5_d7_contest,
                     d9_duplicate_messages, d10_no_feasible, d11_refusals):
            conn = fresh(Path(tmp))      # every case starts from the same clean scenario
            try:
                step(conn)
            except BookingError as exc:
                print(f"!! BookingError: {exc}")
            finally:
                conn.close()


if __name__ == "__main__":
    main()
