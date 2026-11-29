"""Read-only queries: SQL in, domain models out.

Rules for this module:
- Every function takes an open connection (the caller owns transactions).
- Parameters are always bound with '?', never formatted into SQL.
- No business decisions here (no "is this slot feasible?"). That is services/.
"""

import sqlite3
from datetime import datetime

from setuhaul.db.writes import APP_THREAD_PREFIX
from setuhaul.models.domain import (
    Appointment, ChatMessage, Driver, Escalation, EtaEstimate, Notification, RequestStatus,
    Shipment, SlotRequestRecord, SlotView, ThreadSummary,
)

# Shipment statuses that can still need a dock.
_OPEN_SHIPMENT_STATUSES = ("PLANNED", "ASSIGNED", "IN_TRANSIT", "AT_GATE", "WAITING")


def get_driver(conn: sqlite3.Connection, driver_id: str) -> Driver | None:
    row = conn.execute("SELECT * FROM drivers WHERE driver_id = ?", (driver_id,)).fetchone()
    return Driver.model_validate(dict(row)) if row else None


def get_shipment(conn: sqlite3.Connection, shipment_id: str) -> Shipment | None:
    row = conn.execute("SELECT * FROM shipments WHERE shipment_id = ?", (shipment_id,)).fetchone()
    return Shipment.model_validate(dict(row)) if row else None


def open_shipments_for_driver(conn: sqlite3.Connection, driver_id: str) -> list[Shipment]:
    """All shipments this driver may be talking about. More than one = ask which."""
    placeholders = ",".join("?" * len(_OPEN_SHIPMENT_STATUSES))
    rows = conn.execute(
        f"SELECT * FROM shipments WHERE driver_id = ? AND current_status IN ({placeholders}) "
        "ORDER BY original_eta_ts",
        (driver_id, *_OPEN_SHIPMENT_STATUSES),
    ).fetchall()
    return [Shipment.model_validate(dict(r)) for r in rows]


# Like the seed's v_latest_eta, but only updates already recorded at `as_of` count.
# Fallback when none is visible: shipments.latest_eta_ts only if the shipment has NO
# timestamped updates at all (that column copies the newest update, so it would leak a
# future one); otherwise the original plan. rowid breaks ties: with a fixed business clock
# two driver updates share created_at, and the later insert must win.
_LATEST_ETA_AS_OF = """
SELECT s.shipment_id,
       COALESCE(u.declared_eta_ts,
                CASE WHEN EXISTS (SELECT 1 FROM eta_updates x WHERE x.shipment_id = s.shipment_id)
                     THEN s.original_eta_ts
                     ELSE COALESCE(s.latest_eta_ts, s.original_eta_ts) END) AS effective_eta_ts,
       COALESCE(u.source_type, 'ORIGINAL_PLAN') AS eta_source,
       COALESCE(u.confidence_code, 'HIGH') AS eta_confidence
FROM shipments s
LEFT JOIN eta_updates u ON u.rowid = (
    SELECT e.rowid FROM eta_updates e
    WHERE e.shipment_id = s.shipment_id AND julianday(e.created_at) <= julianday(:as_of)
    ORDER BY julianday(e.created_at) DESC, e.rowid DESC LIMIT 1)
WHERE s.shipment_id = :shipment_id
"""


def latest_eta(conn: sqlite3.Connection, shipment_id: str, as_of: datetime) -> EtaEstimate | None:
    """The ETA we believed at `as_of` (business time). Updates recorded later are ignored."""
    row = conn.execute(
        _LATEST_ETA_AS_OF, {"shipment_id": shipment_id, "as_of": as_of.isoformat()}
    ).fetchone()
    return EtaEstimate.model_validate(dict(row)) if row else None


def current_appointment(conn: sqlite3.Connection, shipment_id: str) -> Appointment | None:
    """The shipment's one active appointment (guaranteed unique by a DB index)."""
    row = conn.execute(
        "SELECT * FROM appointments WHERE shipment_id = ? AND is_current = 1 "
        "AND appointment_status IN ('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS')",
        (shipment_id,),
    ).fetchone()
    return Appointment.model_validate(dict(row)) if row else None


def get_slot(conn: sqlite3.Connection, slot_id: str) -> SlotView | None:
    row = conn.execute(
        "SELECT * FROM v_slot_availability WHERE slot_id = ?", (slot_id,)
    ).fetchone()
    return SlotView.model_validate(dict(row)) if row else None


def slots_starting_between(
    conn: sqlite3.Connection,
    facility_id: str,
    start_from: datetime,
    start_before: datetime,
) -> list[SlotView]:
    """Every slot (any status) at a facility whose start falls in [start_from, start_before).

    julianday() converts each '+05:30' timestamp to an absolute instant, so this is
    correct even when the bounds come from a UTC clock. (Plain string comparison
    would silently break the moment two timestamps carry different offsets.)
    """
    rows = conn.execute(
        "SELECT * FROM v_slot_availability "
        "WHERE facility_id = ? "
        "  AND julianday(slot_start_ts) >= julianday(?) "
        "  AND julianday(slot_start_ts) <  julianday(?) "
        "ORDER BY julianday(slot_start_ts), dock_code",
        (facility_id, start_from.isoformat(), start_before.isoformat()),
    ).fetchall()
    return [SlotView.model_validate(dict(r)) for r in rows]

def get_request(conn: sqlite3.Connection, request_seq: int) -> SlotRequestRecord | None:
    row = conn.execute(
        "SELECT * FROM slot_requests WHERE request_seq = ?", (request_seq,)
    ).fetchone()
    return SlotRequestRecord.model_validate(dict(row)) if row else None


def pending_request_for_shipment(
    conn: sqlite3.Connection, shipment_id: str
) -> SlotRequestRecord | None:
    row = conn.execute(
        "SELECT * FROM slot_requests WHERE shipment_id = ? AND status = 'PENDING'",
        (shipment_id,),
    ).fetchone()
    return SlotRequestRecord.model_validate(dict(row)) if row else None


def open_window_for_slot(
    conn: sqlite3.Connection, slot_id: str, wall_now: datetime
) -> datetime | None:
    """decide_after of a still-open window on this slot, if one exists."""
    row = conn.execute(
        "SELECT decide_after FROM slot_requests "
        "WHERE slot_id = ? AND status = 'PENDING' AND julianday(decide_after) > julianday(?) "
        "ORDER BY request_seq LIMIT 1",
        (slot_id, wall_now.isoformat()),
    ).fetchone()
    return datetime.fromisoformat(row["decide_after"]) if row else None

def due_pending_requests(
    conn: sqlite3.Connection, slot_id: str, wall_now: datetime
) -> list[SlotRequestRecord]:
    """PENDING requests on this slot whose window has closed, in arrival order."""
    rows = conn.execute(
        "SELECT * FROM slot_requests WHERE slot_id = ? AND status = 'PENDING' "
        "AND julianday(decide_after) <= julianday(?) ORDER BY request_seq",
        (slot_id, wall_now.isoformat()),
    ).fetchall()
    return [SlotRequestRecord.model_validate(dict(r)) for r in rows]


def driver_for_email(conn: sqlite3.Connection, email: str) -> Driver | None:
    row = conn.execute(
        "SELECT d.* FROM app_users u JOIN drivers d ON d.driver_id = u.driver_id "
        "WHERE u.email = ?",
        (email.strip(),),
    ).fetchone()
    return Driver.model_validate(dict(row)) if row else None


def driver_for_cognito_sub(conn: sqlite3.Connection, sub: str) -> Driver | None:
    """Driver linked to this Cognito user (Level 2), or None if not linked."""
    row = conn.execute(
        "SELECT d.* FROM app_users u JOIN drivers d ON d.driver_id = u.driver_id "
        "WHERE u.cognito_sub = ?",
        (sub,),
    ).fetchone()
    return Driver.model_validate(dict(row)) if row else None


def thread_owner(conn: sqlite3.Connection, thread_id: str) -> str | None:
    """driver_id that owns this thread, or None if no such thread."""
    row = conn.execute(
        "SELECT driver_id FROM chat_threads WHERE thread_id = ?", (thread_id,)
    ).fetchone()
    return row["driver_id"] if row else None


def messages_for_thread(
    conn: sqlite3.Connection, thread_id: str, limit: int = 50
) -> list[ChatMessage]:
    """The last `limit` messages, oldest first (chat display order)."""
    rows = conn.execute(
        "SELECT * FROM ("
        "  SELECT rowid AS _pos, * FROM chat_messages WHERE thread_id = ? "
        "  ORDER BY rowid DESC LIMIT ?"
        ") ORDER BY _pos",
        (thread_id, limit),
    ).fetchall()
    return [ChatMessage.model_validate(dict(r)) for r in rows]


def threads_for_driver(
    conn: sqlite3.Connection, driver_id: str, limit: int = 30
) -> list[ThreadSummary]:
    """This driver's app chats that have at least one message, most recently active first.

    Seed chats from the client's dataset are left out: the agent has no memory of them.
    """
    rows = conn.execute(
        "SELECT t.thread_id, t.opened_at, "
        "  (SELECT f.message_text FROM chat_messages f "
        "   WHERE f.thread_id = t.thread_id AND f.sender_type = 'DRIVER' "
        "   ORDER BY f.rowid LIMIT 1) AS first_message "
        "FROM chat_threads t JOIN chat_messages m ON m.thread_id = t.thread_id "
        "WHERE t.driver_id = ? AND t.thread_id LIKE ? "
        "GROUP BY t.thread_id "
        "ORDER BY MAX(m.rowid) DESC "
        "LIMIT ?",
        (driver_id, f"{APP_THREAD_PREFIX}%", limit),
    ).fetchall()
    return [ThreadSummary.model_validate(dict(r)) for r in rows]

def latest_request_for_shipment(
    conn: sqlite3.Connection, shipment_id: str
) -> SlotRequestRecord | None:
    row = conn.execute(
        "SELECT * FROM slot_requests WHERE shipment_id = ? ORDER BY request_seq DESC LIMIT 1",
        (shipment_id,),
    ).fetchone()
    return SlotRequestRecord.model_validate(dict(row)) if row else None


def last_agent_message(conn: sqlite3.Connection, thread_id: str) -> str | None:
    row = conn.execute(
        "SELECT message_text FROM chat_messages WHERE thread_id = ? AND sender_type = 'AGENT' "
        "ORDER BY rowid DESC LIMIT 1",
        (thread_id,),
    ).fetchone()
    return row["message_text"] if row else None


def due_request_slots_for_driver(
    conn: sqlite3.Connection, driver_id: str, wall_now: datetime
) -> list[str]:
    """Slots where this driver has a PENDING request whose window has closed."""
    rows = conn.execute(
        "SELECT DISTINCT slot_id FROM slot_requests WHERE driver_id = ? AND status = 'PENDING' "
        "AND julianday(decide_after) <= julianday(?)",
        (driver_id, wall_now.isoformat()),
    ).fetchall()
    return [r["slot_id"] for r in rows]


def notifications_for_driver(
    conn: sqlite3.Connection, driver_id: str, after_id: int, since: datetime, limit: int
) -> list[Notification]:
    """This driver's notifications with id > after_id, created at or after `since`."""
    rows = conn.execute(
        "SELECT n.*, r.offered_slot_id FROM notifications n "
        "JOIN slot_requests r ON r.request_seq = n.request_seq "
        "WHERE n.driver_id = ? AND n.notification_id > ? "
        "AND julianday(n.created_at) >= julianday(?) "
        "ORDER BY n.notification_id LIMIT ?",
        (driver_id, after_id, since.isoformat(), limit),
    ).fetchall()
    return [Notification.model_validate(dict(r)) for r in rows]


def thread_opened_at(conn: sqlite3.Connection, thread_id: str, driver_id: str) -> datetime | None:
    """When this driver's thread was opened, or None if missing / owned by someone else."""
    row = conn.execute(
        "SELECT opened_at FROM chat_threads WHERE thread_id = ? AND driver_id = ?",
        (thread_id, driver_id),
    ).fetchone()
    return datetime.fromisoformat(row["opened_at"]) if row else None


def system_notices_since_last_agent_reply(conn: sqlite3.Connection, thread_id: str) -> list[str]:
    """SYSTEM messages (delivered notifications) the agent has not replied after yet."""
    rows = conn.execute(
        "SELECT message_text FROM chat_messages WHERE thread_id = ? AND sender_type = 'SYSTEM' "
        "AND rowid > COALESCE((SELECT MAX(rowid) FROM chat_messages "
        "                      WHERE thread_id = ? AND sender_type = 'AGENT'), 0) "
        "ORDER BY rowid",
        (thread_id, thread_id),
    ).fetchall()
    return [r["message_text"] for r in rows]


def last_driver_message(conn: sqlite3.Connection, thread_id: str) -> str | None:
    """The driver's own latest words (cleaned on the way in). Quoted to support, never rewritten."""
    row = conn.execute(
        "SELECT message_text FROM chat_messages WHERE thread_id = ? AND sender_type = 'DRIVER' "
        "ORDER BY rowid DESC LIMIT 1",
        (thread_id,),
    ).fetchone()
    return row["message_text"] if row else None


def recent_agent_replies(conn: sqlite3.Connection, thread_id: str, n: int) -> list[str]:
    """The last n AGENT replies in this thread, newest first."""
    rows = conn.execute(
        "SELECT message_text FROM chat_messages WHERE thread_id = ? AND sender_type = 'AGENT' "
        "ORDER BY rowid DESC LIMIT ?",
        (thread_id, n),
    ).fetchall()
    return [r["message_text"] for r in rows]


def open_handoff_for(
    conn: sqlite3.Connection, driver_id: str, shipment_id: str
) -> Escalation | None:
    """An OPEN hand-off covering this shipment: one for it, or one for the driver with no
    shipment known (e.g. an emergency before we knew which delivery)."""
    row = conn.execute(
        "SELECT * FROM escalations WHERE driver_id = ? AND status = 'OPEN' AND level = 'HANDOFF' "
        "AND (shipment_id = ? OR shipment_id IS NULL) ORDER BY escalation_id LIMIT 1",
        (driver_id, shipment_id),
    ).fetchone()
    return Escalation.model_validate(dict(row)) if row else None


def get_escalation(conn: sqlite3.Connection, escalation_id: int) -> Escalation | None:
    row = conn.execute(
        "SELECT * FROM escalations WHERE escalation_id = ?", (escalation_id,)
    ).fetchone()
    return Escalation.model_validate(dict(row)) if row else None


def list_escalations(
    conn: sqlite3.Connection, status: str | None, limit: int = 100
) -> list[Escalation]:
    """Newest first. status=None means all."""
    rows = conn.execute(
        "SELECT * FROM escalations WHERE (? IS NULL OR status = ?) "
        "ORDER BY escalation_id DESC LIMIT ?",
        (status, status, limit),
    ).fetchall()
    return [Escalation.model_validate(dict(r)) for r in rows]
