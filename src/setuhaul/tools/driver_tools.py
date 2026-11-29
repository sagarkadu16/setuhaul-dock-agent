"""Tools the driver's agent may call. Each returns a JSON-safe dict for the LLM."""

from typing import Any

from setuhaul.db import queries
from setuhaul.services.booking import BookingError
from setuhaul.services.shipments import ShipmentChoice, choose_shipment
from setuhaul.services.slots import feasible_slots
from setuhaul.tools.context import ToolContext
from setuhaul.models.domain import EtaConfidence, RequestStatus
from setuhaul.services.contention import check_request, submit_request
from setuhaul.services import escalation
from setuhaul.services import eta as eta_service

HANDOFF_MESSAGE = ("Support has this delivery. Do not offer or request slots for it. Tell the "
                   "driver our support team has been told and will contact them. You can still "
                   "answer questions about the shipment.")


MAX_OPTIONS = 3


def _ask_which(choice: ShipmentChoice) -> dict[str, Any]:
    if not choice.options:
        return {"error": "You have no open shipments."}
    return {
        "needs_choice": True,
        "message": "Ask the driver which shipment this is about.",
        "options": [s.shipment_id for s in choice.options],
    }


def my_shipment_status(ctx: ToolContext, shipment_id: str | None = None) -> dict[str, Any]:
    try:
        choice = choose_shipment(ctx.conn, ctx.driver_id, shipment_id)
    except BookingError as e:
        return {"error": str(e)}
    if choice.shipment is None:
        return _ask_which(choice)

    s = choice.shipment
    eta = queries.latest_eta(ctx.conn, s.shipment_id, ctx.business_clock.now())
    appt = queries.current_appointment(ctx.conn, s.shipment_id)
    slot = queries.get_slot(ctx.conn, appt.slot_id) if appt else None
    return {
        "shipment_id": s.shipment_id,
        "priority": s.priority_code.value,
        "status": s.current_status,
        "eta": (eta.effective_eta_ts if eta else s.original_eta_ts).isoformat(),
        "current_slot": None if slot is None else {
            "slot_id": slot.slot_id, "dock": slot.dock_code,
            "start": slot.slot_start_ts.isoformat(), "end": slot.slot_end_ts.isoformat(),
        },
    }


def record_eta(
    ctx: ToolContext,
    arrival_time: str | None = None,
    delay_minutes: int | None = None,
    approximate: bool = False,
    shipment_id: str | None = None,
) -> dict[str, Any]:
    try:
        choice = choose_shipment(ctx.conn, ctx.driver_id, shipment_id)
        if choice.shipment is None:
            return _ask_which(choice)
        said = queries.last_driver_message(ctx.conn, ctx.thread_id) if ctx.thread_id else None
        eta = eta_service.record_driver_eta(
            ctx.conn, ctx.driver_id, choice.shipment.shipment_id,
            now=ctx.business_clock.now(), clock_time=arrival_time,
            delay_minutes=delay_minutes, approximate=approximate, driver_text=said,
        )
    except (BookingError, eta_service.InvalidEta) as e:
        return {"error": str(e)}
    low = eta.eta_confidence == EtaConfidence.LOW
    return {
        "shipment_id": eta.shipment_id,
        "eta": eta.effective_eta_ts.isoformat(),
        "confidence": eta.eta_confidence.value,
        "needs_confirmation": low,
        "message": ("Recorded as an estimate. Ask the driver to confirm the exact arrival time "
                    f"(e.g. 'Is that {eta.effective_eta_ts:%H:%M}?') before requesting a slot. "
                    "If they confirm, call record_eta again with that exact time." if low else
                    "Recorded. If the driver wants a new slot, call slot_options."),
    }


def slot_options(ctx: ToolContext, shipment_id: str | None = None) -> dict[str, Any]:
    try:
        choice = choose_shipment(ctx.conn, ctx.driver_id, shipment_id)
    except BookingError as e:
        return {"error": str(e)}
    if choice.shipment is None:
        return _ask_which(choice)

    s = choice.shipment
    if queries.open_handoff_for(ctx.conn, ctx.driver_id, s.shipment_id):
        return {"shipment_id": s.shipment_id, "escalated": True, "message": HANDOFF_MESSAGE}

    eta = queries.latest_eta(ctx.conn, s.shipment_id, ctx.business_clock.now())
    eta_ts = eta.effective_eta_ts if eta else s.original_eta_ts
    slots = feasible_slots(ctx.conn, s, eta_ts, ctx.business_clock.now())[:MAX_OPTIONS]
    if not slots:       # Python decides: no slot left means a human has to find one
        escalation.no_valid_slot(
            ctx.conn, ctx.driver_id, s.shipment_id, ctx.wall_clock.now(),
            thread_id=ctx.thread_id, context=f"no feasible slot after ETA {eta_ts:%H:%M}",
        )
        ctx.shown_slots.clear()
        return {"shipment_id": s.shipment_id, "options": [], "escalated": True,
                "message": "No valid slot is open. " + HANDOFF_MESSAGE}

    ctx.shown_slots[:] = slots
    return {
        "shipment_id": s.shipment_id,
        "options": [
            {"slot_id": v.slot_id, "dock": v.dock_code,
             "start": v.slot_start_ts.isoformat(), "end": v.slot_end_ts.isoformat()}
            for v in slots
        ],
    }

def _slot_brief(ctx: ToolContext, slot_id: str | None) -> dict[str, Any] | None:
    slot = queries.get_slot(ctx.conn, slot_id) if slot_id else None
    return None if slot is None else {
        "slot_id": slot.slot_id, "dock": slot.dock_code,
        "start": slot.slot_start_ts.isoformat(), "end": slot.slot_end_ts.isoformat(),
    }


def request_slot(
    ctx: ToolContext, slot_id: str, shipment_id: str | None = None
) -> dict[str, Any]:
    try:
        choice = choose_shipment(ctx.conn, ctx.driver_id, shipment_id)
        if choice.shipment is None:
            return _ask_which(choice)
        rec = submit_request(
            ctx.conn, ctx.driver_id, choice.shipment.shipment_id, slot_id,
            business_now=ctx.business_clock.now(), wall_now=ctx.wall_clock.now(),
        )
    except BookingError as e:
        return {"error": str(e)}
    ctx.shown_slots.clear()     # chosen: stop offering buttons
    return {
        "status": rec.status.value,
        "slot": _slot_brief(ctx, rec.slot_id),
        "message": "Request received. Other trucks may want this slot. Tell the driver the "
                   "decision will appear here as a notification in a few seconds, so they don't "
                   "need to ask again. Do not call check_my_request now.",
    }


def check_my_request(ctx: ToolContext, shipment_id: str | None = None) -> dict[str, Any]:
    try:
        choice = choose_shipment(ctx.conn, ctx.driver_id, shipment_id)
        if choice.shipment is None:
            return _ask_which(choice)
        latest = queries.latest_request_for_shipment(ctx.conn, choice.shipment.shipment_id)
        if latest is None:
            return {"error": "No slot request found. Offer slot options first."}
        rec = check_request(
            ctx.conn, ctx.driver_id, latest.request_seq,
            business_now=ctx.business_clock.now(), wall_now=ctx.wall_clock.now(),
        )
    except BookingError as e:
        return {"error": str(e)}

    result: dict[str, Any] = {"status": rec.status.value, "slot": _slot_brief(ctx, rec.slot_id)}
    ctx.shown_slots.clear()
    if rec.status == RequestStatus.PENDING:
        result["message"] = "Still deciding. Tell the driver the result will appear here shortly."
    elif rec.status == RequestStatus.WON:
        result["message"] = "Booked. Confirm the slot to the driver."
    else:
        offered = queries.get_slot(ctx.conn, rec.offered_slot_id) if rec.offered_slot_id else None
        if offered is not None:
            ctx.shown_slots.append(offered)
        result["reason"] = rec.decision_note
        result["offered_slot"] = _slot_brief(ctx, rec.offered_slot_id)
        result["message"] = "Not booked. Explain the reason and offer the offered_slot."
    return result


def report_emergency(ctx: ToolContext, shipment_id: str | None = None) -> dict[str, Any]:
    """Hand an emergency to support. No free text from the LLM: support reads the driver's
    own words, quoted from the stored chat."""
    try:
        choice = choose_shipment(ctx.conn, ctx.driver_id, shipment_id)
    except BookingError as e:
        return {"error": str(e)}
    # Unknown which delivery? Escalate anyway: an emergency must not wait for a menu.
    shipment = choice.shipment.shipment_id if choice.shipment else None
    escalation.report_emergency(ctx.conn, ctx.driver_id, ctx.thread_id, shipment, ctx.wall_clock.now())
    ctx.shown_slots.clear()
    return {
        "escalated": True,
        "message": "Support has been alerted. Tell the driver: our support team will contact "
                   "them shortly. If anyone is hurt or in danger, call 112 now. Do not offer slots.",
    }
