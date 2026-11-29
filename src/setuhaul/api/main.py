import sqlite3
import logging
import time
from typing import Literal

from fastapi import FastAPI, HTTPException, status, Query, Request

from setuhaul.api.deps import ChatDriverId, Conn, DriverId, SupportUser
from setuhaul.api.schemas import (
    AuthConfigOut, ChatIn, ChatOut, EscalationOut, EscalationsOut, HistoryOut, LoginIn,
    LoginOut, MessageOut, NotificationOut, NotificationsOut, ResolveIn, SlotChip,
    SupportLoginOut, SupportMeOut, ThreadOut, ThreadSummaryOut, ThreadsOut,
)
from setuhaul.models.domain import Escalation, EscalationStatus, SlotView
from setuhaul.clock import SystemClock, get_clock
from setuhaul.services import chat, escalation, notifications
from setuhaul.services.identity import (
    LoginFailed, login, InvalidSession, driver_for_session, support_login,
)
from setuhaul.services.sanitize import InvalidMessage
from setuhaul.agent.runner import run_turn
from setuhaul.config import get_settings
from setuhaul.logging_setup import new_request_id, request_id_var, setup_logging


def api_docs_urls(app_env: str) -> dict:
    """/docs lists every route and schema: handy on a laptop, a free map for attackers when deployed."""
    if app_env == "dev":
        return {}
    return {"docs_url": None, "redoc_url": None, "openapi_url": None}


app = FastAPI(title="SetuHaul Dock Agent", version="0.1.0", **api_docs_urls(get_settings().app_env))
wall_clock = SystemClock()

setup_logging(json_logs=get_settings().app_env != "dev")
log = logging.getLogger(__name__)


@app.middleware("http")
async def request_id_and_access_log(request: Request, call_next):
    """Tag everything logged during this request with one id; log one line per request."""
    rid = new_request_id(request.headers.get("x-request-id"))
    token = request_id_var.set(rid)
    started = time.perf_counter()
    try:
        response = await call_next(request)
        log.info("%s %s -> %s in %.0f ms", request.method, request.url.path,
                 response.status_code, (time.perf_counter() - started) * 1000)
    finally:
        request_id_var.reset(token)
    response.headers["X-Request-ID"] = rid
    return response


def _chip(slot: SlotView) -> SlotChip:
    return SlotChip(slot_id=slot.slot_id, dock=slot.dock_code,
                    start=slot.slot_start_ts, end=slot.slot_end_ts)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/login")
def login_route(body: LoginIn, conn: sqlite3.Connection = Conn) -> LoginOut:
    if get_settings().auth_mode != "local":
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not Found")
    try:
        driver, token = login(conn, body.email)
    except LoginFailed as e:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, str(e)) from e
    thread_id = chat.start_thread(conn, driver.driver_id, wall_clock.now())
    return LoginOut(token=token, thread_id=thread_id, driver_name=driver.driver_name)


@app.post("/chat")
def chat_route(
    body: ChatIn, driver_id: str = ChatDriverId, conn: sqlite3.Connection = Conn
) -> ChatOut:
    try:
        turn = run_turn(
            conn, driver_id, body.thread_id, body.text, body.client_msg_id,
            business_clock=get_clock(), wall_clock=wall_clock,
        )
    except InvalidMessage as e:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(e)) from e
    except chat.NotYourThread as e:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(e)) from e
    return ChatOut(reply=turn.reply, slots=[_chip(s) for s in turn.slots])


@app.get("/notifications")
def notifications_route(
    thread_id: str = Query(min_length=1, max_length=64),
    after: int = Query(default=0, ge=0),
    driver_id: str = DriverId,
    conn: sqlite3.Connection = Conn,
) -> NotificationsOut:
    """New decision messages for the logged-in driver, after notification id `after`.

    GET although it may write: the writes (deciding a due window, storing the message
    once) are idempotent and would happen anyway, so repeating the call changes nothing.
    Not rate limited like /chat: it costs no LLM call.
    """
    try:
        delivered = notifications.poll(
            conn, driver_id, thread_id, after,
            business_now=get_clock().now(), wall_now=wall_clock.now(),
        )
    except chat.NotYourThread as e:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(e)) from e
    return NotificationsOut(notifications=[
        NotificationOut(
            id=d.notification.notification_id, kind=d.notification.kind,
            text=d.notification.message_text, created_at=d.notification.created_at,
            slots=[_chip(d.offered_slot)] if d.offered_slot else [],
        )
        for d in delivered
    ])


@app.get("/history")
def history_route(
    thread_id: str = Query(min_length=1, max_length=64),
    limit: int = Query(default=50, ge=1, le=200),
    driver_id: str = DriverId,
    conn: sqlite3.Connection = Conn,
) -> HistoryOut:
    try:
        msgs = chat.history(conn, driver_id, thread_id, limit)
    except chat.NotYourThread as e:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(e)) from e
    return HistoryOut(
        thread_id=thread_id,
        messages=[
            MessageOut(sender=m.sender_type, text=m.message_text, sent_at=m.message_ts)
            for m in msgs
        ],
    )


@app.get("/threads")
def list_threads_route(driver_id: str = DriverId, conn: sqlite3.Connection = Conn) -> ThreadsOut:
    """The logged-in driver's chats that have messages, most recently active first."""
    return ThreadsOut(threads=[
        ThreadSummaryOut(thread_id=t.thread_id, opened_at=t.opened_at, first_message=t.first_message)
        for t in chat.list_threads(conn, driver_id)
    ])


@app.post("/threads", status_code=status.HTTP_201_CREATED)
def start_thread_route(driver_id: str = DriverId, conn: sqlite3.Connection = Conn) -> ThreadOut:
    """Open a new chat for the logged-in driver (works in both AUTH_MODEs)."""
    try:
        driver = driver_for_session(conn, driver_id)
    except InvalidSession as e:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, str(e)) from e
    thread_id = chat.start_thread(conn, driver.driver_id, wall_clock.now())
    return ThreadOut(thread_id=thread_id, driver_name=driver.driver_name)

@app.get("/auth/config")
def auth_config() -> AuthConfigOut:
    """Unauthenticated: the UI calls this before anyone has logged in."""
    s = get_settings()
    if s.auth_mode == "cognito":
        return AuthConfigOut(mode="cognito", region=s.cognito_region, client_id=s.cognito_client_id)
    return AuthConfigOut(mode="local")


# --- Support team ----------------------------------------------------------------

def _escalation_out(e: Escalation) -> EscalationOut:
    return EscalationOut(
        id=e.escalation_id, driver_id=e.driver_id, thread_id=e.thread_id,
        shipment_id=e.shipment_id, level=e.level, category=e.category, severity=e.severity,
        summary=e.summary, status=e.status, created_at=e.created_at,
        resolved_at=e.resolved_at, resolved_by=e.resolved_by, resolution_note=e.resolution_note,
    )


@app.post("/support/login")
def support_login_route(body: LoginIn) -> SupportLoginOut:
    """AUTH_MODE=local only: allow-listed emails (SUPPORT_EMAILS). Cognito mode uses OTP."""
    if get_settings().auth_mode != "local":
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not Found")
    try:
        email, token = support_login(body.email)
    except LoginFailed as e:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, str(e)) from e
    return SupportLoginOut(token=token, email=email)


@app.get("/support/me")
def support_me_route(user: str = SupportUser) -> SupportMeOut:
    """Lets the support UI check a fresh Cognito login really is a support account."""
    return SupportMeOut(user=user)


@app.get("/support/escalations")
def list_escalations_route(
    status_: Literal["OPEN", "RESOLVED", "ALL"] = Query(default="OPEN", alias="status"),
    user: str = SupportUser,
    conn: sqlite3.Connection = Conn,
) -> EscalationsOut:
    """Open hand-offs first, then by severity, then newest."""
    wanted = None if status_ == "ALL" else EscalationStatus(status_)
    return EscalationsOut(escalations=[
        _escalation_out(e) for e in escalation.list_for_support(conn, wanted)
    ])


@app.post("/support/escalations/{escalation_id}/resolve")
def resolve_escalation_route(
    escalation_id: int, body: ResolveIn, user: str = SupportUser,
    conn: sqlite3.Connection = Conn,
) -> EscalationOut:
    """Close it. For a HANDOFF this lets the agent book slots for that shipment again."""
    try:
        resolved = escalation.resolve(conn, escalation_id, user, body.note, wall_clock.now())
    except escalation.EscalationNotFound as e:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(e)) from e
    except escalation.AlreadyResolved as e:
        raise HTTPException(status.HTTP_409_CONFLICT, str(e)) from e
    return _escalation_out(resolved)
