"""Driver-declared ETA: the LLM extracts the numbers, Python does the maths and the confidence.

Rules:
- clock_time "HH:MM" (24 h) is read as today in the business clock's timezone.
- delay_minutes ("late by one hour") is added to the ORIGINAL planned ETA, as in the seed
  (SHP1013: planned 10:00, "late by one hour" -> 11:00).
- Confidence is HIGH for an exact time. It is LOW for a delay, when the LLM marks the time
  approximate, or when the driver's own words hedge ("around", "between", "12:30-13:00").
  The last check reads the stored message, so a wrong LLM flag cannot make a guess look firm.
- The time must not be in the past. Stored with created_at = business now, so as_of reads see it.
"""

import re
import sqlite3
from datetime import datetime, timedelta

from setuhaul.db import queries, writes
from setuhaul.db.connection import immediate_transaction
from setuhaul.models.domain import EtaEstimate
from setuhaul.services.booking import owned_shipment

MAX_DELAY_MIN = 24 * 60
NOTE_MAX_CHARS = 200
_HHMM = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
_HEDGE = re.compile(
    r"\b(around|about|approx\w*|roughly|maybe|probably|between|or so|lagbhag|takriban|late by)\b"
    r"|\d\s*(-|to)\s*\d|\d\s*ish\b",
    re.IGNORECASE,
)


class InvalidEta(ValueError):
    """The stated time can't be used. str(error) is safe to show to the driver."""


def hedged(text: str | None) -> bool:
    return bool(text and _HEDGE.search(text))


def confidence_for(*, delay_minutes: int | None, approximate: bool, driver_text: str | None) -> str:
    if delay_minutes is not None or approximate or hedged(driver_text):
        return "LOW"
    return "HIGH"


def resolve_eta(
    planned_eta: datetime, now: datetime, *, clock_time: str | None, delay_minutes: int | None
) -> datetime:
    if (clock_time is None) == (delay_minutes is None):
        raise InvalidEta("Give exactly one of arrival_time or delay_minutes.")
    if clock_time is not None:
        m = _HHMM.match(clock_time.strip())
        if not m:
            raise InvalidEta(f"{clock_time!r} is not a 24-hour HH:MM time.")
        eta = now.replace(hour=int(m[1]), minute=int(m[2]), second=0, microsecond=0)
    else:
        if not 0 < delay_minutes <= MAX_DELAY_MIN:
            raise InvalidEta(f"delay_minutes must be between 1 and {MAX_DELAY_MIN}.")
        eta = planned_eta + timedelta(minutes=delay_minutes)
    if eta < now:
        raise InvalidEta(f"{eta:%H:%M} is earlier than now ({now:%H:%M}). Ask for the new time.")
    return eta


def record_driver_eta(
    conn: sqlite3.Connection,
    driver_id: str,
    shipment_id: str,
    *,
    now: datetime,
    clock_time: str | None = None,
    delay_minutes: int | None = None,
    approximate: bool = False,
    driver_text: str | None = None,
) -> EtaEstimate:
    with immediate_transaction(conn):
        shipment = owned_shipment(conn, driver_id, shipment_id)
        eta = resolve_eta(shipment.original_eta_ts, now,
                          clock_time=clock_time, delay_minutes=delay_minutes)
        confidence = confidence_for(delay_minutes=delay_minutes, approximate=approximate,
                                    driver_text=driver_text)
        said = " ".join((driver_text or "").split())[:NOTE_MAX_CHARS]
        writes.insert_eta_update(
            conn, shipment_id=shipment_id, driver_id=driver_id, eta=eta, confidence=confidence,
            note=f"Via driver chat. Driver said: \"{said}\"" if said else "Via driver chat.",
            now=now,
        )
    return queries.latest_eta(conn, shipment_id, now)
