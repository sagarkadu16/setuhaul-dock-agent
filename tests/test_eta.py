"""ETA as of a business time, and driver-declared ETAs recorded from chat. No LLM."""

from datetime import datetime

import pytest

from setuhaul.clock import FixedClock, get_clock
from setuhaul.config import get_settings
from setuhaul.db import queries
from setuhaul.db.connection import open_db
from setuhaul.db.scenario import load_scenario
from setuhaul.services import chat
from setuhaul.services.booking import NotYourShipment
from setuhaul.services.eta import InvalidEta, record_driver_eta
from setuhaul.tools import driver_tools as dt
from setuhaul.tools.context import ToolContext

SCENARIO = "two_drivers_one_slot"     # business clock 09:40 IST, 4 Aug 2026


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTH_MODE", "local")
    monkeypatch.setenv("APP_DB_PATH", str(tmp_path / "app.db"))
    monkeypatch.setenv("CHECKPOINT_DB_PATH", str(tmp_path / "checkpoints.db"))
    get_settings.cache_clear()
    load_scenario(SCENARIO)
    with open_db() as c:
        yield c
    get_settings.cache_clear()


def at(conn_now: datetime, hhmm: str) -> datetime:
    h, m = map(int, hhmm.split(":"))
    return conn_now.replace(hour=h, minute=m, second=0, microsecond=0)


def ctx_for(conn, driver_id: str) -> ToolContext:
    clock = get_clock()
    thread = chat.start_thread(conn, driver_id, clock.now())
    return ToolContext(conn, driver_id, clock, FixedClock(clock.now()), thread_id=thread)


def say(conn, ctx: ToolContext, text: str, msg_id: str) -> None:
    chat.record_driver_message(conn, ctx.driver_id, ctx.thread_id, text, msg_id,
                               ctx.wall_clock.now())


# --- as_of: updates recorded after "now" are not believed yet ----------------------

def test_future_eta_update_is_ignored_until_it_was_recorded(conn):
    now = get_clock().now()                                    # 09:40
    early = queries.latest_eta(conn, "SHP1015", now)           # ETA010 is created at 16:25
    assert (early.effective_eta_ts, early.eta_source) == (at(now, "17:30"), "ORIGINAL_PLAN")
    later = queries.latest_eta(conn, "SHP1015", at(now, "16:30"))
    assert (later.effective_eta_ts, later.eta_source, later.eta_confidence) == (
        at(now, "18:30"), "DRIVER_DECLARED", "HIGH")


def test_newest_visible_update_wins(conn):
    now = get_clock().now()
    assert queries.latest_eta(conn, "SHP1006", now).effective_eta_ts == at(now, "11:20")   # 09:35
    before = queries.latest_eta(conn, "SHP1006", at(now, "09:00"))                        # 08:50 only
    assert (before.effective_eta_ts, before.eta_confidence) == (at(now, "10:50"), "MEDIUM")


def test_shipment_without_updates_keeps_its_latest_eta_column(conn):
    # SHP1009: no eta_updates rows; latest_eta_ts 10:50 vs original 10:45.
    assert queries.latest_eta(conn, "SHP1009", get_clock().now()).effective_eta_ts == at(
        get_clock().now(), "10:50")


# --- record_driver_eta -------------------------------------------------------------

def test_exact_time_is_high_confidence_and_becomes_the_latest_eta(conn):
    now = get_clock().now()
    eta = record_driver_eta(conn, "DRV012", "SHP1012", now=now, clock_time="11:45",
                            driver_text="reaching at 11:45")
    assert (eta.effective_eta_ts, eta.eta_source, eta.eta_confidence) == (
        at(now, "11:45"), "DRIVER_DECLARED", "HIGH")
    row = conn.execute("SELECT reported_by_driver_id, note FROM eta_updates "
                       "WHERE shipment_id = 'SHP1012' ORDER BY rowid DESC LIMIT 1").fetchone()
    assert row["reported_by_driver_id"] == "DRV012" and "reaching at 11:45" in row["note"]
    assert conn.execute("SELECT latest_eta_ts FROM shipments WHERE shipment_id = 'SHP1012'"
                        ).fetchone()[0] == at(now, "11:45").isoformat()


@pytest.mark.parametrize("kwargs", [
    {"clock_time": "11:45", "approximate": True},                         # LLM says vague
    {"clock_time": "11:45", "driver_text": "around 11:45"},                # driver's words hedge
    {"clock_time": "12:30", "driver_text": "between 12:30-13:00"},         # a range
])
def test_vague_times_are_low_confidence(conn, kwargs):
    eta = record_driver_eta(conn, "DRV012", "SHP1012", now=get_clock().now(), **kwargs)
    assert eta.eta_confidence == "LOW"


def test_late_by_is_added_to_the_planned_eta_and_is_low(conn):
    now = get_clock().now()
    eta = record_driver_eta(conn, "DRV013", "SHP1013", now=now, delay_minutes=60,
                            driver_text="I am late by one hour.")
    assert (eta.effective_eta_ts, eta.eta_confidence) == (at(now, "11:00"), "LOW")


def test_two_updates_at_the_same_instant_the_later_one_wins(conn):
    now = get_clock().now()
    record_driver_eta(conn, "DRV012", "SHP1012", now=now, clock_time="11:45")
    assert record_driver_eta(conn, "DRV012", "SHP1012", now=now,
                             clock_time="12:15").effective_eta_ts == at(now, "12:15")


@pytest.mark.parametrize("kwargs, message", [
    ({"clock_time": "09:00"}, "earlier than now"),
    ({"clock_time": "25:00"}, "not a 24-hour"),
    ({"clock_time": "11:00", "delay_minutes": 30}, "exactly one"),
    ({}, "exactly one"),
    ({"delay_minutes": 0}, "between 1 and"),
])
def test_bad_input_is_refused_and_nothing_is_written(conn, kwargs, message):
    before = conn.execute("SELECT COUNT(*) FROM eta_updates").fetchone()[0]
    with pytest.raises(InvalidEta, match=message):
        record_driver_eta(conn, "DRV012", "SHP1012", now=get_clock().now(), **kwargs)
    assert conn.execute("SELECT COUNT(*) FROM eta_updates").fetchone()[0] == before


def test_cannot_record_eta_for_someone_elses_shipment(conn):
    with pytest.raises(NotYourShipment):
        record_driver_eta(conn, "DRV012", "SHP1006", now=get_clock().now(), clock_time="11:45")


# --- the tool ------------------------------------------------------------------------

def test_tool_uses_the_drivers_own_words_and_slot_options_follow_the_new_eta(conn):
    ctx = ctx_for(conn, "DRV006")
    say(conn, ctx, "running late, around 13:30 now", "m1")
    out = dt.record_eta(ctx, arrival_time="13:30")             # LLM forgot approximate=True
    assert out["confidence"] == "LOW" and out["needs_confirmation"] is True
    options = dt.slot_options(ctx)["options"]
    assert options and all(o["start"] >= "2026-08-04T13:30" for o in options)


def test_tool_asks_which_shipment_when_ambiguous(conn):
    out = dt.record_eta(ctx_for(conn, "DRV007"), arrival_time="12:30")
    assert out["needs_choice"] is True and set(out["options"]) == {"SHP1007", "SHP1016"}


def test_tool_returns_errors_as_data(conn):
    out = dt.record_eta(ctx_for(conn, "DRV012"), arrival_time="08:00")
    assert "earlier than now" in out["error"]
