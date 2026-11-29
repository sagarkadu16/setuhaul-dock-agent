"""Write statements. Callers must run these inside immediate_transaction()."""

import sqlite3
from datetime import datetime
import uuid

# Threads this app creates. The client's seed chats (THR001...) don't have the dash.
APP_THREAD_PREFIX = "THR-"


def retire_appointment(
    conn: sqlite3.Connection, appointment_id: str, now: datetime, reason: str
) -> None:
    conn.execute(
        "UPDATE appointments SET appointment_status = 'CANCELLED', is_current = 0, "
        "cancelled_at = ?, cancellation_reason = ?, updated_at = ? "
        "WHERE appointment_id = ?",
        (now.isoformat(), reason, now.isoformat(), appointment_id),
    )


def insert_appointment(
    conn: sqlite3.Connection,
    appointment_id: str,
    shipment_id: str,
    slot_id: str,
    now: datetime,
    replaces: str | None,
) -> None:
    conn.execute(
        "INSERT INTO appointments (appointment_id, shipment_id, slot_id, appointment_status, "
        "booking_source, is_current, booked_at, confirmed_at, replaced_appointment_id, updated_at) "
        "VALUES (?, ?, ?, 'CONFIRMED', 'DRIVER_CHAT', 1, ?, ?, ?, ?)",
        (appointment_id, shipment_id, slot_id, now.isoformat(), now.isoformat(), replaces, now.isoformat()),
    )

def insert_eta_update(
    conn: sqlite3.Connection,
    *,
    shipment_id: str,
    driver_id: str,
    eta: datetime,
    confidence: str,           # 'LOW' | 'MEDIUM' | 'HIGH' (seed CHECK constraint)
    note: str,
    now: datetime,
) -> str:
    """Append a driver-declared ETA and keep shipments.latest_eta_ts in step with it."""
    eta_update_id = f"ETA-{uuid.uuid4().hex[:10].upper()}"
    conn.execute(
        "INSERT INTO eta_updates (eta_update_id, shipment_id, source_type, reported_by_driver_id, "
        "declared_eta_ts, confidence_code, note, created_at) "
        "VALUES (?, ?, 'DRIVER_DECLARED', ?, ?, ?, ?, ?)",
        (eta_update_id, shipment_id, driver_id, eta.isoformat(), confidence, note, now.isoformat()),
    )
    conn.execute(
        "UPDATE shipments SET latest_eta_ts = ?, updated_at = ? WHERE shipment_id = ?",
        (eta.isoformat(), now.isoformat(), shipment_id),
    )
    return eta_update_id


def insert_request(
    conn: sqlite3.Connection,
    slot_id: str,
    shipment_id: str,
    driver_id: str,
    requested_at: datetime,
    decide_after: datetime,
) -> int:
    cur = conn.execute(
        "INSERT INTO slot_requests (slot_id, shipment_id, driver_id, requested_at, decide_after) "
        "VALUES (?, ?, ?, ?, ?)",
        (slot_id, shipment_id, driver_id, requested_at.isoformat(), decide_after.isoformat()),
    )
    return cur.lastrowid  # the AUTOINCREMENT request_seq


def decide_request(
    conn: sqlite3.Connection,
    request_seq: int,
    status: str,
    decided_at: datetime,
    note: str,
    *,
    appointment_id: str | None = None,
    offered_slot_id: str | None = None,
) -> None:
    conn.execute(
        "UPDATE slot_requests SET status = ?, decided_at = ?, decision_note = ?, "
        "appointment_id = ?, offered_slot_id = ? "
        "WHERE request_seq = ? AND status = 'PENDING'",
        (status, decided_at.isoformat(), note, appointment_id, offered_slot_id, request_seq),
    )


def insert_thread(
    conn: sqlite3.Connection, driver_id: str, shipment_id: str | None, now: datetime
) -> str:
    thread_id = f"{APP_THREAD_PREFIX}{uuid.uuid4().hex[:12]}"
    conn.execute(
        "INSERT INTO chat_threads (thread_id, driver_id, shipment_id, opened_at, "
        "thread_status, thread_intent) VALUES (?, ?, ?, ?, 'OPEN', 'UNKNOWN')",
        (thread_id, driver_id, shipment_id, now.isoformat()),
    )
    return thread_id


def insert_chat_message(
    conn: sqlite3.Connection,
    thread_id: str,
    sender_type: str,          # 'DRIVER' | 'AGENT' | 'SYSTEM'
    text: str,
    now: datetime,
    *,
    external_id: str | None = None,
    requires_review: bool = False,
) -> str | None:
    """Return the new message id, or None if this external_id was already stored."""
    message_id = f"MSG-{uuid.uuid4().hex[:12]}"
    cur = conn.execute(
        "INSERT INTO chat_messages (chat_message_id, thread_id, sender_type, message_text, "
        "message_ts, external_message_id, requires_human_review) VALUES (?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT (thread_id, external_message_id) WHERE external_message_id IS NOT NULL "
        "DO NOTHING",
        (message_id, thread_id, sender_type, text, now.isoformat(), external_id, int(requires_review)),
    )
    return message_id if cur.rowcount == 1 else None


def insert_notification(
    conn: sqlite3.Connection,
    driver_id: str,
    request_seq: int,
    kind: str,
    text: str,
    now: datetime,
) -> None:
    """Outbox row for a decision. UNIQUE(request_seq): a decision is announced once."""
    conn.execute(
        "INSERT INTO notifications (driver_id, request_seq, kind, message_text, created_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (driver_id, request_seq, kind, text, now.isoformat()),
    )


def insert_escalation(
    conn: sqlite3.Connection,
    *,
    driver_id: str,
    thread_id: str | None,
    shipment_id: str | None,
    level: str,
    category: str,
    severity: str,
    summary: str,
    dedupe_key: str,
    now: datetime,
) -> int | None:
    """Return the new escalation id, or None if this issue is already OPEN (dedupe_key)."""
    cur = conn.execute(
        "INSERT INTO escalations (driver_id, thread_id, shipment_id, level, category, severity, "
        "summary, dedupe_key, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT (dedupe_key) WHERE status = 'OPEN' DO NOTHING",
        (driver_id, thread_id, shipment_id, level, category, severity, summary, dedupe_key,
         now.isoformat()),
    )
    return cur.lastrowid if cur.rowcount == 1 else None


def resolve_escalation(
    conn: sqlite3.Connection, escalation_id: int, resolved_by: str, note: str, now: datetime
) -> bool:
    """Close an OPEN escalation. False if it doesn't exist or was already resolved."""
    cur = conn.execute(
        "UPDATE escalations SET status = 'RESOLVED', resolved_at = ?, resolved_by = ?, "
        "resolution_note = ? WHERE escalation_id = ? AND status = 'OPEN'",
        (now.isoformat(), resolved_by, note, escalation_id),
    )
    return cur.rowcount == 1
