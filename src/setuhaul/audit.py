"""Data audit of the client's seed database: one function per issue, each one SQL query.

Usage:  uv run python -m setuhaul.audit            (prints every check)
        uv run python -m setuhaul.audit A04 A11    (only these checks)

Read-only: opens the seed DB with mode=ro, never the working app.db.
Each check returns its SQL; run_check() executes it, so the SQL printed is the SQL run.
Times are compared with julianday(), which understands the stored +05:30 offset.
"""

import sqlite3
import sys
from collections.abc import Callable
from dataclasses import dataclass

from setuhaul.config import get_settings
from setuhaul.db.connection import open_db

ACTIVE = "('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS')"   # same set as ux_active_appointment_per_slot
LIVE_SHIPMENT = "('ASSIGNED','IN_TRANSIT','WAITING','IN_DOCK')"  # not COMPLETED / CANCELLED
SNAPSHOT_NOW = "2026-08-04T09:40:00+05:30"                      # scenario clock (APP_CLOCK)


@dataclass(frozen=True)
class Check:
    check_id: str
    title: str
    why: str
    sql: Callable[[], str]


CHECKS: list[Check] = []


def check(check_id: str, title: str, why: str):
    """Register a function returning SQL as an audit check."""
    def register(fn: Callable[[], str]) -> Callable[[], str]:
        CHECKS.append(Check(check_id, title, why, fn))
        return fn
    return register


# --- Capacity and dock rules ------------------------------------------------------

@check("A01", "Open slot during a dock breakdown or maintenance window",
       "The slot looks bookable but the dock cannot be used then.")
def open_slot_during_dock_event() -> str:
    return """
SELECT sl.slot_id, d.dock_code, sl.slot_start_ts, sl.slot_end_ts, sl.slot_status,
       e.dock_event_id, e.event_type, e.event_start_ts, e.event_end_ts
FROM appointment_slots sl
JOIN docks d ON d.dock_id = sl.dock_id
JOIN dock_status_events e ON e.dock_id = sl.dock_id
WHERE e.event_type IN ('BREAKDOWN','MAINTENANCE')
  AND sl.slot_status = 'OPEN'
  AND julianday(sl.slot_start_ts) < julianday(COALESCE(e.event_end_ts, '9999-12-31'))
  AND julianday(sl.slot_end_ts)   > julianday(e.event_start_ts)
ORDER BY sl.slot_start_ts"""


@check("A02", "Active appointment on a slot blocked by a dock event",
       "A booking the driver believes in sits on a dock that is down.")
def active_appointment_on_blocked_slot() -> str:
    return f"""
SELECT a.appointment_id, a.shipment_id, a.appointment_status, sl.slot_id, d.dock_code,
       sl.slot_start_ts, sl.slot_status, sl.block_reason
FROM appointments a
JOIN appointment_slots sl ON sl.slot_id = a.slot_id
JOIN docks d ON d.dock_id = sl.dock_id
WHERE a.appointment_status IN {ACTIVE} AND sl.slot_status <> 'OPEN'
ORDER BY sl.slot_start_ts"""


@check("A03", "Load heavier than the dock it is booked on (e.g. 20 t docks D1/D3)",
       "The dock cannot physically take the truck; the booking is invalid.")
def overweight_on_booked_dock() -> str:
    return f"""
SELECT a.appointment_id, s.shipment_id, s.load_weight_kg, d.dock_code,
       d.max_vehicle_weight_kg, a.appointment_status
FROM appointments a
JOIN shipments s ON s.shipment_id = a.shipment_id
JOIN appointment_slots sl ON sl.slot_id = a.slot_id
JOIN docks d ON d.dock_id = sl.dock_id
WHERE a.appointment_status IN {ACTIVE} AND s.load_weight_kg > d.max_vehicle_weight_kg"""


@check("A04", "Expected unload longer than the slot it is booked on",
       "The truck overruns into the next booking on the same dock.")
def unload_longer_than_slot() -> str:
    return f"""
SELECT a.appointment_id, s.shipment_id, s.expected_unload_min,
       CAST(ROUND((julianday(sl.slot_end_ts) - julianday(sl.slot_start_ts)) * 1440) AS INTEGER)
           AS slot_min,
       d.dock_code, sl.slot_start_ts, a.appointment_status
FROM appointments a
JOIN shipments s ON s.shipment_id = a.shipment_id
JOIN appointment_slots sl ON sl.slot_id = a.slot_id
JOIN docks d ON d.dock_id = sl.dock_id
WHERE a.appointment_status IN {ACTIVE}
  AND s.expected_unload_min >
      ROUND((julianday(sl.slot_end_ts) - julianday(sl.slot_start_ts)) * 1440)  -- float: 59.9999 -> 60
ORDER BY s.shipment_id"""


@check("A05", "Current appointment the truck can no longer reach after its latest ETA",
       "The booked slot is already lost; it should be released or re-planned.")
def appointment_missed_by_latest_eta() -> str:
    return f"""
SELECT s.shipment_id, a.appointment_id, a.appointment_status, sl.slot_start_ts,
       le.effective_eta_ts, le.eta_source, le.eta_confidence,
       CAST(ROUND((julianday(le.effective_eta_ts) - julianday(sl.slot_start_ts)) * 1440) AS INTEGER)
           AS late_by_min
FROM appointments a
JOIN shipments s ON s.shipment_id = a.shipment_id
JOIN appointment_slots sl ON sl.slot_id = a.slot_id
JOIN v_latest_eta le ON le.shipment_id = s.shipment_id
WHERE a.is_current = 1 AND a.appointment_status IN ('PENDING_CONFIRMATION','CONFIRMED')
  AND julianday(le.effective_eta_ts) > julianday(sl.slot_start_ts)
ORDER BY late_by_min DESC"""


@check("A06", "Open slots starting at or after the RULE005 last-new-start time (21:00)",
       "The slot table offers starts the facility rule says need manual approval.")
def slots_after_last_start_rule() -> str:
    return """
SELECT sl.slot_id, sl.facility_id, d.dock_code, sl.slot_start_ts, sl.slot_status,
       r.rule_id, r.rule_value AS last_new_start
FROM appointment_slots sl
JOIN docks d ON d.dock_id = sl.dock_id
JOIN facility_rules r ON r.facility_id = sl.facility_id
     AND r.rule_type = 'LAST_NEW_START_TIME' AND r.active_flag = 1
WHERE substr(sl.slot_start_ts, 12, 5) >= r.rule_value
ORDER BY sl.slot_start_ts, d.dock_code"""


@check("A07", "Overlapping slots on the same dock",
       "UNIQUE(dock_id, start, end) blocks exact duplicates only; overlaps double-sell a dock.")
def overlapping_slots_same_dock() -> str:
    return """
SELECT a.dock_id, a.slot_id AS slot_a, a.slot_start_ts AS a_start, a.slot_end_ts AS a_end,
       b.slot_id AS slot_b, b.slot_start_ts AS b_start, b.slot_end_ts AS b_end
FROM appointment_slots a
JOIN appointment_slots b ON b.dock_id = a.dock_id AND a.slot_id < b.slot_id
WHERE julianday(a.slot_start_ts) < julianday(b.slot_end_ts)
  AND julianday(b.slot_start_ts) < julianday(a.slot_end_ts)"""


@check("A08", "Shipment that no dock at its facility can take (type, reefer, weight)",
       "No slot search can ever succeed; it must go to a human at once.")
def shipment_with_no_compatible_dock() -> str:
    return f"""
SELECT s.shipment_id, s.destination_facility_id, s.load_weight_kg, s.required_dock_type,
       s.temperature_control_required
FROM shipments s
WHERE s.current_status IN {LIVE_SHIPMENT}
  AND NOT EXISTS (
      SELECT 1 FROM docks d
      WHERE d.facility_id = s.destination_facility_id AND d.dock_status = 'ACTIVE'
        AND (s.required_dock_type = 'ANY' OR d.dock_type = s.required_dock_type)
        AND (s.temperature_control_required = 0 OR d.supports_refrigerated = 1)
        AND s.load_weight_kg <= d.max_vehicle_weight_kg)"""


@check("A09", "Shipment's required_dock_type contradicts facility rules (RULE003 reefer, RULE004 > 25 t)",
       "Rules and shipment data disagree; trusting either alone books the wrong dock.")
def dock_type_vs_facility_rules() -> str:
    return f"""
SELECT s.shipment_id, s.load_weight_kg, s.temperature_control_required, s.required_dock_type,
       CASE WHEN s.temperature_control_required = 1 AND s.required_dock_type <> 'REEFER'
                THEN 'reefer load not marked REEFER'
            WHEN s.load_weight_kg > CAST(r4.rule_value AS INTEGER) AND s.required_dock_type <> 'HEAVY'
                THEN 'over ' || r4.rule_value || ' kg but not marked HEAVY'
       END AS conflict
FROM shipments s
LEFT JOIN facility_rules r4 ON r4.facility_id = s.destination_facility_id
     AND r4.rule_type = 'HEAVY_DOCK_REQUIRED_KG' AND r4.active_flag = 1
WHERE s.current_status IN {LIVE_SHIPMENT}
  AND ((s.temperature_control_required = 1 AND s.required_dock_type <> 'REEFER')
    OR (r4.rule_value IS NOT NULL AND s.load_weight_kg > CAST(r4.rule_value AS INTEGER)
        AND s.required_dock_type <> 'HEAVY'))"""


# --- ETA and identity ---------------------------------------------------------------

@check("A10", "ETA update recorded after the snapshot clock (09:40)",
       "A 'latest ETA' from the future is used today unless the reader filters by as_of.")
def eta_update_after_snapshot() -> str:
    return f"""
SELECT eta_update_id, shipment_id, declared_eta_ts, confidence_code, created_at
FROM eta_updates
WHERE julianday(created_at) > julianday('{SNAPSHOT_NOW}')
ORDER BY created_at"""


@check("A11", "shipments.latest_eta_ts disagrees with the newest eta_updates row",
       "Two sources of 'latest ETA'; code reading the column gets a different answer.")
def latest_eta_column_vs_updates() -> str:
    return """
SELECT s.shipment_id, s.latest_eta_ts AS shipments_column,
       le.effective_eta_ts AS v_latest_eta, le.eta_source
FROM shipments s
JOIN v_latest_eta le ON le.shipment_id = s.shipment_id
WHERE le.eta_source <> 'ORIGINAL_PLAN'
  AND julianday(s.latest_eta_ts) <> julianday(le.effective_eta_ts)"""


@check("A12", "Low-confidence ETA (range or vague delay)",
       "Booking against a guess wastes a slot; confirm the time first.")
def low_confidence_eta() -> str:
    return """
SELECT le.shipment_id, le.effective_eta_ts, le.eta_confidence, le.eta_note
FROM v_latest_eta le
WHERE le.eta_confidence = 'LOW'"""


@check("A13", "Driver with more than one live shipment",
       "A message without a shipment id is ambiguous; the agent must ask which one.")
def driver_with_two_live_shipments() -> str:
    return f"""
SELECT driver_id, COUNT(*) AS live_shipments,
       GROUP_CONCAT(shipment_id || ' (' || current_status || ')', ', ') AS shipments
FROM shipments
WHERE current_status IN {LIVE_SHIPMENT}
GROUP BY driver_id HAVING COUNT(*) > 1
ORDER BY driver_id"""


@check("A14", "Chat thread with no shipment linked",
       "Nothing to look up until the driver says which delivery it is.")
def thread_without_shipment() -> str:
    return """
SELECT thread_id, driver_id, thread_status, thread_intent, opened_at
FROM chat_threads WHERE shipment_id IS NULL"""


# --- Conversation and messaging ---------------------------------------------------

@check("A15", "Duplicate delay threads / messages for the same shipment (WhatsApp retry)",
       "Processing both books twice or answers twice.")
def duplicate_threads() -> str:
    return """
SELECT t.driver_id, t.shipment_id, t.thread_intent,
       GROUP_CONCAT(t.thread_id, ', ') AS threads,
       (SELECT GROUP_CONCAT(m.chat_message_id || ' ext=' || COALESCE(m.external_message_id, '-'), ', ')
          FROM chat_messages m JOIN chat_threads t2 ON t2.thread_id = m.thread_id
         WHERE t2.shipment_id = t.shipment_id AND m.is_duplicate = 1) AS flagged_duplicate_msgs
FROM chat_threads t
WHERE t.shipment_id IS NOT NULL
GROUP BY t.driver_id, t.shipment_id, t.thread_intent
HAVING COUNT(*) > 1"""


@check("A16", "Operational email QUEUED or FAILED",
       "An unsent email is not a confirmation; the warehouse may not know.")
def undelivered_operational_messages() -> str:
    return """
SELECT o.operational_message_id, o.shipment_id, o.appointment_id, o.channel,
       o.recipient_address, o.delivery_status, a.appointment_status
FROM operational_messages o
LEFT JOIN appointments a ON a.appointment_id = o.appointment_id
WHERE o.delivery_status IN ('QUEUED','FAILED')"""


@check("A17", "Facility contact with no email",
       "Escalations that need email to this role cannot be sent.")
def contact_without_email() -> str:
    return """
SELECT contact_id, facility_id, contact_role, contact_name, phone
FROM facility_contacts
WHERE email IS NULL OR TRIM(email) = ''"""


# --- Status consistency -----------------------------------------------------------

@check("A18", "NO_SHOW appointment while the shipment is still ASSIGNED / live",
       "The shipment looks plannable but its slot was forfeited; no current booking exists.")
def no_show_but_shipment_live() -> str:
    return f"""
SELECT a.appointment_id, a.shipment_id, a.appointment_status, a.is_current,
       s.current_status,
       (SELECT COUNT(*) FROM appointments x
         WHERE x.shipment_id = s.shipment_id AND x.is_current = 1
           AND x.appointment_status IN {ACTIVE}) AS active_appointments_now
FROM appointments a
JOIN shipments s ON s.shipment_id = a.shipment_id
WHERE a.appointment_status = 'NO_SHOW' AND s.current_status IN {LIVE_SHIPMENT}"""


@check("A19", "Cancelled shipment that still has an active appointment or a chat",
       "A dead load holds capacity or gets slot answers.")
def cancelled_shipment_activity() -> str:
    return f"""
SELECT * FROM (
  SELECT s.shipment_id, s.current_status,
         (SELECT GROUP_CONCAT(a.appointment_id || ':' || a.appointment_status, ', ')
            FROM appointments a WHERE a.shipment_id = s.shipment_id
             AND a.appointment_status IN {ACTIVE}) AS active_appointments,
         (SELECT GROUP_CONCAT(t.thread_id, ', ') FROM chat_threads t
           WHERE t.shipment_id = s.shipment_id) AS threads
  FROM shipments s
  WHERE s.current_status = 'CANCELLED')
WHERE active_appointments IS NOT NULL OR threads IS NOT NULL"""


@check("A20", "Dock marked ACTIVE while a breakdown is in progress at the snapshot",
       "docks.dock_status alone says the dock is fine; only the event table says otherwise.")
def dock_active_during_breakdown() -> str:
    return f"""
SELECT d.dock_id, d.dock_code, d.dock_status, e.dock_event_id, e.event_type,
       e.event_start_ts, e.event_end_ts
FROM docks d
JOIN dock_status_events e ON e.dock_id = d.dock_id
WHERE d.dock_status = 'ACTIVE' AND e.event_type IN ('BREAKDOWN','MAINTENANCE')
  AND julianday(e.event_start_ts) <= julianday('{SNAPSHOT_NOW}')
  AND julianday(COALESCE(e.event_end_ts, '9999-12-31')) > julianday('{SNAPSHOT_NOW}')"""


@check("A21", "Appointment status change timestamped after the snapshot clock (09:40)",
       "The snapshot already contains future no-shows/cancellations, which free slots early.")
def appointment_change_after_snapshot() -> str:
    return f"""
SELECT a.appointment_id, a.shipment_id, a.slot_id, sl.slot_start_ts, a.appointment_status,
       a.cancelled_at, a.updated_at
FROM appointments a
JOIN appointment_slots sl ON sl.slot_id = a.slot_id
WHERE julianday(a.updated_at) > julianday('{SNAPSHOT_NOW}')
ORDER BY a.updated_at"""


# --- Runner -----------------------------------------------------------------------

def run_check(conn: sqlite3.Connection, c: Check) -> tuple[list[str], list[sqlite3.Row]]:
    cur = conn.execute(c.sql())
    columns = [d[0] for d in cur.description]
    return columns, cur.fetchall()


def _print(c: Check, columns: list[str], rows: list[sqlite3.Row]) -> None:
    print(f"=== {c.check_id}  {c.title}")
    print(f"why: {c.why}")
    print(f"sql:{c.sql()}")
    print(f"rows: {len(rows)}")
    if rows:
        print(" | ".join(columns))
        for r in rows:
            print(" | ".join("NULL" if v is None else str(v) for v in r))
    print()


def main(argv: list[str]) -> int:
    wanted = set(argv)
    with open_db(get_settings().seed_db_path, read_only=True) as conn:
        for c in CHECKS:
            if wanted and c.check_id not in wanted:
                continue
            columns, rows = run_check(conn, c)
            _print(c, columns, rows)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
