"""Escalation to the support team. Python decides when, how serious, and what support reads.

Two levels:
- HANDOFF (emergency, no valid slot): a human must act. Slot requests for that shipment
  are refused until support resolves it. The agent can still answer questions.
- REVIEW (prompt injection, repeated agent failures): a human should look. The agent
  carries on, because these triggers are heuristics and often fire on innocent chats.

The LLM can only trigger EMERGENCY, through a tool with no free-text argument. Every
summary is built here from DB facts plus the driver's own stored words, never LLM text.
"""

import logging
import sqlite3
from datetime import datetime

from setuhaul.db import queries, writes
from setuhaul.db.connection import immediate_transaction
from setuhaul.models.domain import (
    Escalation, EscalationCategory, EscalationLevel, EscalationStatus, Priority, Severity,
)
from setuhaul.services.booking import BookingError

log = logging.getLogger(__name__)

LEVEL = {
    EscalationCategory.EMERGENCY: EscalationLevel.HANDOFF,
    EscalationCategory.NO_VALID_SLOT: EscalationLevel.HANDOFF,
    EscalationCategory.PROMPT_INJECTION: EscalationLevel.REVIEW,
    EscalationCategory.AGENT_FAILURE: EscalationLevel.REVIEW,
}

QUOTE_MAX_CHARS = 300   # enough to understand, short enough to scan on the support page
FAILURES_BEFORE_REVIEW = 2


class EscalatedToSupport(BookingError):
    """A hand-off is open for this shipment. str(error) is safe to show to the driver."""


class EscalationNotFound(Exception):
    pass


class AlreadyResolved(Exception):
    pass


def severity_for(category: EscalationCategory, priority: Priority | None) -> Severity:
    if category == EscalationCategory.EMERGENCY:
        return Severity.CRITICAL                      # people or cargo may be at risk
    if category == EscalationCategory.NO_VALID_SLOT:  # as urgent as the load itself
        return {Priority.CRITICAL: Severity.CRITICAL, Priority.HIGH: Severity.HIGH}.get(
            priority, Severity.MEDIUM)
    if category == EscalationCategory.AGENT_FAILURE:
        return Severity.MEDIUM                        # a driver is stuck without help
    return Severity.LOW                               # PROMPT_INJECTION: look when free


def _quote(text: str | None) -> str:
    if not text:
        return "(no message)"
    one_line = " ".join(text.split())
    return one_line if len(one_line) <= QUOTE_MAX_CHARS else one_line[:QUOTE_MAX_CHARS] + "…"


def _dedupe_key(
    category: EscalationCategory, driver_id: str, shipment_id: str | None, thread_id: str | None
) -> str:
    """One open ticket per issue: per shipment if we know it, else per chat, else per driver."""
    scope = (f"shipment:{shipment_id}" if shipment_id
             else f"thread:{thread_id}" if thread_id else f"driver:{driver_id}")
    return f"{category}:{scope}"


def escalate_in_tx(
    conn: sqlite3.Connection,
    category: EscalationCategory,
    *,
    driver_id: str,
    detail: str,
    now: datetime,
    shipment_id: str | None = None,
    thread_id: str | None = None,
) -> int | None:
    """Record an escalation inside the caller's transaction (the trigger and the ticket
    commit together, or neither). Returns the new id, or None if already open."""
    if not conn.in_transaction:
        raise RuntimeError("escalate_in_tx() must run inside immediate_transaction()")

    driver = queries.get_driver(conn, driver_id)
    shipment = queries.get_shipment(conn, shipment_id) if shipment_id else None
    who = f"{driver.driver_name} ({driver_id})" if driver else driver_id
    what = f"shipment {shipment_id} ({shipment.priority_code})" if shipment else "shipment not known"
    summary = f"{who}, {what}. {detail}"

    new_id = writes.insert_escalation(
        conn,
        driver_id=driver_id, thread_id=thread_id, shipment_id=shipment_id,
        level=LEVEL[category], category=category,
        severity=severity_for(category, shipment.priority_code if shipment else None),
        summary=summary,
        dedupe_key=_dedupe_key(category, driver_id, shipment_id, thread_id),
        now=now,
    )
    if new_id is not None:
        log.warning("escalation %s %s driver=%s shipment=%s thread=%s",
                    new_id, category, driver_id, shipment_id, thread_id)
    return new_id


def escalate(conn: sqlite3.Connection, category: EscalationCategory, **kwargs) -> int | None:
    """escalate_in_tx() in its own transaction."""
    with immediate_transaction(conn):
        return escalate_in_tx(conn, category, **kwargs)


# --- Triggers with their own wording -------------------------------------------------

def report_emergency(
    conn: sqlite3.Connection, driver_id: str, thread_id: str | None,
    shipment_id: str | None, now: datetime,
) -> int | None:
    said = queries.last_driver_message(conn, thread_id) if thread_id else None
    return escalate(
        conn, EscalationCategory.EMERGENCY, driver_id=driver_id, shipment_id=shipment_id,
        thread_id=thread_id, now=now,
        detail=f"Driver reported an emergency. Driver said: \"{_quote(said)}\"",
    )


def no_valid_slot_in_tx(
    conn: sqlite3.Connection, driver_id: str, shipment_id: str, now: datetime,
    *, thread_id: str | None = None, context: str,
) -> int | None:
    return escalate_in_tx(
        conn, EscalationCategory.NO_VALID_SLOT, driver_id=driver_id, shipment_id=shipment_id,
        thread_id=thread_id, now=now,
        detail=f"No valid dock slot is open for this load ({context}). Needs a manual slot.",
    )


def no_valid_slot(conn: sqlite3.Connection, *args, **kwargs) -> int | None:
    """no_valid_slot_in_tx() in its own transaction."""
    with immediate_transaction(conn):
        return no_valid_slot_in_tx(conn, *args, **kwargs)


def flagged_message_in_tx(
    conn: sqlite3.Connection, driver_id: str, thread_id: str, text: str, now: datetime
) -> int | None:
    return escalate_in_tx(
        conn, EscalationCategory.PROMPT_INJECTION, driver_id=driver_id, thread_id=thread_id,
        now=now,
        detail=f"Message looks like an attempt to override the assistant. "
               f"Driver said: \"{_quote(text)}\"",
    )


def agent_failures(
    conn: sqlite3.Connection, driver_id: str, thread_id: str, fallback_reply: str, now: datetime
) -> int | None:
    """REVIEW once the last FAILURES_BEFORE_REVIEW replies in a chat were all the fallback."""
    recent = queries.recent_agent_replies(conn, thread_id, FAILURES_BEFORE_REVIEW)
    if len(recent) < FAILURES_BEFORE_REVIEW or any(r != fallback_reply for r in recent):
        return None
    return escalate(
        conn, EscalationCategory.AGENT_FAILURE, driver_id=driver_id, thread_id=thread_id,
        now=now,
        detail=f"The assistant failed {FAILURES_BEFORE_REVIEW} turns in a row. "
               f"Driver last said: \"{_quote(queries.last_driver_message(conn, thread_id))}\"",
    )


# --- Guard and support actions --------------------------------------------------------

def require_no_handoff(conn: sqlite3.Connection, driver_id: str, shipment_id: str) -> None:
    """Raise EscalatedToSupport if support has this shipment. Call inside the booking tx."""
    if queries.open_handoff_for(conn, driver_id, shipment_id) is not None:
        raise EscalatedToSupport(
            "Our support team is handling this delivery now, so I can't request a slot. "
            "They will contact you."
        )


def list_for_support(conn: sqlite3.Connection, status: EscalationStatus | None) -> list[Escalation]:
    """Open hand-offs first, then by severity, then newest. What support should do next."""
    items = queries.list_escalations(conn, status)
    return sorted(items, key=lambda e: (
        e.status != EscalationStatus.OPEN,
        e.level != EscalationLevel.HANDOFF,
        -e.severity.rank,
        -e.escalation_id,
    ))


def resolve(
    conn: sqlite3.Connection, escalation_id: int, resolved_by: str, note: str, now: datetime
) -> Escalation:
    with immediate_transaction(conn):
        if not writes.resolve_escalation(conn, escalation_id, resolved_by, note, now):
            existing = queries.get_escalation(conn, escalation_id)
            if existing is None:
                raise EscalationNotFound(f"No escalation {escalation_id}")
            raise AlreadyResolved(f"Escalation {escalation_id} is already resolved")
    log.info("escalation %s resolved by %s", escalation_id, resolved_by)
    return queries.get_escalation(conn, escalation_id)
