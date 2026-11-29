# Gaps — what is not built or not proven

Every item was found while preparing docs 01/02/05/06 and is backed by code or a recorded run.

## Not built yet

| # | Gap | Evidence | Where it shows |
|---|---|---|---|
| G1 | **Warehouse confirmation step.** Bookings are written `CONFIRMED` directly. No `PENDING_CONFIRMATION` / awaiting-warehouse state. | [writes.py:33](../src/setuhaul/db/writes.py#L33) | 02 #6, #12; 06 |
| G2 | **Holds with expiry.** Nothing reserves a slot while a driver decides; the only timer is the 10 s contest window. | [contention.py:43-61](../src/setuhaul/services/contention.py#L43-L61) | 02 #6; 06 |
| ~~G3~~ | **Resolved:** `record_eta` tool + `services/eta.py` write `DRIVER_DECLARED` rows with HIGH/LOW confidence. | [tests/test_eta.py](../tests/test_eta.py) (18 tests); live chats 01–05 | 02 #1, #3 |
| ~~G4~~ | **Resolved:** `latest_eta(conn, shipment_id, as_of)` ignores updates created after business now. | [tests/test_eta.py](../tests/test_eta.py); trace D3 | 01 A10; 02 #3 |
| G5 | **ETA confidence does not affect decisions.** LOW now triggers a confirmation question, but feasibility and contest ranking treat a LOW ETA like a firm one. | [slots.py](../src/setuhaul/services/slots.py), [priority.py](../src/setuhaul/services/priority.py) have no confidence input | 01 A12; 02 #3 |
| G6 | **Cross-thread duplicate detection.** Dedupe is `(thread_id, external_message_id)`; THR009 (new id, new thread, same text) is not caught. | [app_schema.sql:37-39](../src/setuhaul/db/app_schema.sql#L37-L39); trace D9 `is_retry=False` | 01 A15; 02 #9 |
| G7 | **RULE005 (no new start after 21:00 without approval).** Out of scope per CLAUDE.md. | audit A06 (5 slots) | 01 A06; 02 #12 |
| G8 | **Dock events in feasibility.** `check_slot` reads slot status only, not `dock_status_events`. | [slots.py:29](../src/setuhaul/services/slots.py#L29); audit A01, A20 | 01 A01 |
| G9 | **Re-validation of existing bookings.** Overweight (A03), too-short (A04) and unreachable (A05) current appointments are not flagged or released. | audit A03/A04/A05 | 01; 05 limits |
| G10 | **Long-unload approval.** Unload > slot is a hard rejection. CRITICAL SHP1009/SHP1014 (75 min) can never get a 60-min standard slot and are escalated. | [slots.py:45](../src/setuhaul/services/slots.py#L45); trace D7 | 02 #7, #12 |
| G11 | **Facility-level recalculation** (optional decision 8). | — | 02 #8 |
| G12 | **Seed chat replay / inbox.** The seed's THR001–THR012 are not processed by the agent; the app only handles chats it creates. | [writes.py:7-8](../src/setuhaul/db/writes.py#L7-L8) (`THR-` prefix for app threads) | 02 #9 |
| G13 | **Email/SMS delivery** of decisions; `operational_messages` and `facility_contacts` are not used by `src/`. | audit A16, A17 | 01 |

## Behaviours found that need a decision

| # | Finding | Evidence |
|---|---|---|
| B1 | **Losers can be offered the same next slot.** SHP1012 and SHP1013 both lost SLOT-JAI-019 and both were offered SLOT-JAI-006, which sets up a second contest. | trace D7 |
| B2 | **Escalation for a truck that already has a valid booking.** `slot_options` for SHP1009 (CONFIRMED APT1009, ETA 10:50, slot 11:00) opened NO_VALID_SLOT, because it looks only for *new* slots and its own slot is OCCUPIED. | trace D7 (`slot_options(DRV009)`), audit A04 |
| B3 | **Silent shipment pick for DRV004.** With SHP1004 (WAITING) and SHP1020 (ASSIGNED), the on-road rule picks SHP1004 without asking. The seed agent asked which one (THR010). | trace D2; [shipments.py:28-29](../src/setuhaul/services/shipments.py#L28-L29) |
| B4 | **`src/` and `app/` disagree on long unloads.** `src` rejects unload > slot; `app/scheduling/rules.py` allows it (assumption A7). | [slots.py:45](../src/setuhaul/services/slots.py#L45) vs [app/scheduling/rules.py:47](../app/scheduling/rules.py#L47) |
| B5 | **The demo slot is free only because of future data.** SLOT-JAI-019's previous holder APT1018 is NO_SHOW with `updated_at` 12:35, after the 09:40 clock. Appointments have no history, so `as_of` can't fix this. Accepted for the 09:40 demo and stated in doc 01; the escalation scenario runs at 16:30 instead. | audit A21 |
| B6 | **Refusal without a reason (live).** Asked for SLOT-JAI-061 (a reefer dock), the model replied "it's not available" and listed slot ids, instead of saying the dock type is wrong. It never called `request_slot`, so Python's reason never reached it. | [chat 04](evidence/chats/04_refusal_invalid_slot.md) |
| B7 | **Hand-off guard not hit live.** In doc 04, turn 2, the model refused on its own (no tool call), so the `request_slot` HANDOFF guard was proven only deterministically (trace D10, tests). | [chat 05](evidence/chats/05_escalation_shp1015.md) |
| B8 | **Hedge words are English/Hinglish only.** Python's LOW-confidence check knows "around", "about", "between", ranges, "lagbhag", "takriban", "late by". Other phrasings rely on the LLM's `approximate` flag. | [services/eta.py](../src/setuhaul/services/eta.py) `_HEDGE` |

## Not proven in this session

| # | Item | Why |
|---|---|---|
| ~~P1~~ | **Done:** 5 live chats with the real model ([evidence/chats/](evidence/chats/)) and evals 9/9 ([evidence/evals_local_output.txt](evidence/evals_local_output.txt)). Each chat ran once at temperature 0; repeated runs could word replies differently. | `scripts/live_chats.py` |
| P4 | **Support page in a browser.** Doc 04 shows the real `/support/escalations` response and maps it to the card from the UI code; it was not screenshotted. | — |
| P2 | **Multi-process / multi-server race.** | Race runs are threads in one process on one SQLite file. |
| P3 | **Brief's own A01–A14 list.** | The brief's tables are images; IDs here are ours (`audit.py`). |
