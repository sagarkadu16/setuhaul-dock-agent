# 02 — Decision Register

Every answer cites code on this branch or a run recorded in [evidence/](evidence/).
Traces come from [`scripts/trace_cases.py`](../scripts/trace_cases.py). It calls the real tool and
service functions directly on a fresh copy of the `two_drivers_one_slot` scenario: business clock
09:40 IST, explicit wall clock, no LLM, no network. Full output:
[evidence/trace_cases.txt](evidence/trace_cases.txt). Section names below (e.g. "trace D7") match
the headings in that file.

**About the LLM.** LLM wording is quoted from **real runs**: `openai/gpt-4.1-mini` via OpenRouter,
temperature 0, same `.env` as the evals, through the production `run_turn` path on temp DBs
([`scripts/live_chats.py`](../scripts/live_chats.py)). Full transcripts with every tool call and
result are in [evidence/chats/](evidence/chats/). The eval suite passes 9/9 with the current
prompt and tools ([evidence/evals_local_output.txt](evidence/evals_local_output.txt)). Messages
the system sends **verbatim** (notifications, escalation summaries) are fixed Python templates
and are quoted exactly.

## Design in one paragraph

Booking a slot is **not first-come-first-served**. `request_slot` puts a PENDING request on a
slot and opens a short **contest window** for it (`decision_window_seconds = 10`,
[config.py:42](../src/setuhaul/config.py#L42)). Later requests for the same slot join the same window
([contention.py:60](../src/setuhaul/services/contention.py#L60)). When the window closes, the first
caller of `resolve_slot` ([contention.py:66](../src/setuhaul/services/contention.py#L66)) ranks every
due request with an ordered priority policy ([priority.py:29-35](../src/setuhaul/services/priority.py#L29-L35)).
It books the best request that still passes the feasibility rules, inside one BEGIN IMMEDIATE
transaction. Each other request is marked LOST and offered the next valid slot, or handed to
support if there is none. The decision, the booking and the driver notifications commit together.

---

| # | Decision | Our answer | Reason | Evidence |
|---|---|---|---|---|
| 1 | What must be collected before showing useful options? | Only two things come from the driver: **which shipment** (asked only if Python can't tell) and **the new arrival time**. That time is recorded with `record_eta`; a vague time is confirmed before any request. **Identity** comes from the session. **Dock type, weight, reefer, unload time and current booking** are read from the DB, never asked. | The brief: don't ask for what the backend holds. Don't trust the driver over the DB. Do capture what only the driver knows. | [tools/context.py:10](../src/setuhaul/tools/context.py#L10) (`driver_id` from session); [shipments.py:19-32](../src/setuhaul/services/shipments.py#L19-L32); [services/eta.py](../src/setuhaul/services/eta.py); [prompts.py:10-16](../src/setuhaul/agent/prompts.py#L10-L16). **Three live chats** ([evidence/chats/](evidence/chats/)): (1) [late with a time](evidence/chats/01_late_with_time.md): DRV006 "reaching Jaipur at 11:20" → `my_shipment_status` → `record_eta(11:20)` HIGH → `slot_options` → *"I found slots after 12:00 for you: Dock D2 from 12:00 to 13:00 …"* Nothing asked. (2) [two shipments](evidence/chats/02_two_shipments.md): DRV007 → `needs_choice` → *"You have two shipments: SHP1007 and SHP1016. Which one do you want me to check the dock slot for?"* → "SHP1016. I will reach at 12:00." → `record_eta` + `slot_options` → three D6 slots. (3) [vague](evidence/chats/03_vague_late_by.md): DRV013 "I am late by one hour." → `record_eta(delay_minutes=60)` LOW → *"You said you will arrive around 11:00. Is that the exact time? Please confirm."* → "Yes, 11:00 is right." → `record_eta(11:00)` HIGH → `slot_options`. |
| 2 | How does a conversation link to the right driver, shipment and appointment? | Driver = verified session. Shipment = the one named by the driver *if it is theirs*; else the single on-road one (IN_TRANSIT/AT_GATE/WAITING); else the single open one; else ask with a list. Appointment = the shipment's one current active appointment (unique index). | The LLM never guesses an id. Ownership is checked on every call. | Trace D2. **DRV004** (SHP1004 WAITING + SHP1020 ASSIGNED): auto-resolves to SHP1004, current slot SLOT-JAI-016 D2 09:00. **DRV007** (two IN_TRANSIT): `{"needs_choice": true, "options": ["SHP1007","SHP1016"]}`. DRV004 asking about SHP1006 → `"Shipment SHP1006 is not assigned to you"`. Seed THR010 has `shipment_id = NULL`. Risk: DRV004's "late by 45 minutes" (THR010) may refer to SHP1020, but the rule picks SHP1004 without asking (see [gaps.md](gaps.md)). |
| 3 | How is the revised ETA set and how sure is it? | **Set:** the driver states it and `record_eta` appends a `DRIVER_DECLARED` row. "HH:MM" = today. "Late by X" = original plan + X. Times in the past are refused. **Read:** the newest row recorded **at or before business now** (`as_of`), else the original plan. `earliest_start = max(ETA, now)`. **Sure:** HIGH for an exact time. LOW for "late by X", for a time the LLM marks approximate, or when the driver's own stored words hedge ("around", "between", a range). LOW makes the agent confirm before requesting; a confirmed time is recorded again as HIGH. | The LLM extracts numbers; Python does the maths and the confidence, and checks the driver's words itself. `as_of` stops future data leaking into "now". | [services/eta.py](../src/setuhaul/services/eta.py), [queries.py `latest_eta`](../src/setuhaul/db/queries.py), [booking.py:47-48](../src/setuhaul/services/booking.py#L47-L48); 18 tests in [tests/test_eta.py](../tests/test_eta.py). Trace D3: **SHP1006** (10:50 MEDIUM at 08:50, 11:20 HIGH at 09:35) → `11:20, DRIVER_DECLARED, HIGH`. **SHP1015** at 09:40 → `17:30, ORIGINAL_PLAN` (its 16:25 update is not visible yet); at 16:30 → `18:30, DRIVER_DECLARED, HIGH`. `record_eta`: "reaching at 11:45" → 11:45 HIGH; "I am late by one hour." → 11:00 LOW; "around 12:45, between 12:30 and 13:00" → 12:45 LOW. Live: chat 03 (LOW → confirmed → HIGH). Still open: confidence does not change feasibility or ranking ([gaps.md](gaps.md) G5). |
| 4 | What makes a slot feasible for a shipment? | All six must pass ([slots.py:26-50](../src/setuhaul/services/slots.py#L26-L50)): (1) slot AVAILABLE (open, no active appointment); (2) starts at or after `max(ETA, now)`; (3) dock type matches unless shipment needs ANY; (4) reefer load → refrigerated dock; (5) load ≤ dock max weight; (6) unload minutes ≤ slot minutes. Search: same facility, now → ETA + 8 h. | Hard physical and safety rules. Every rejection carries plain-English reasons. | Trace D4 (every slot with its verdict). **SHP1010** (reefer, ETA 10:55): feasible = D5 12:00, 13:00, 14:00, 15:00, 16:00. D5 10:00 rejected "starts before the truck can arrive", D5 11:00 "slot is occupied", D2 12:00 "needs a reefer dock, D2 is standard; load needs refrigeration, D2 has none". **SHP1015** (reefer; at 09:40 its ETA is the planned 17:30, see #3): **0 feasible**. D5 17:00 "slot is occupied; starts before the truck can arrive" (its own booking), D5 18:00–21:00 "slot is blocked". At 16:30 with ETA 18:30 the result is the same (doc 04). **SHP1016** (31 t, heavy, 90 min, ETA 12:00): feasible = D6 12:30, 14:00, 15:30, 17:00, 18:30. Standard docks rejected for type, weight ("31000 kg exceeds D2 limit 25000 kg") and length ("unload needs 90 min, slot is 60 min"). |
| 5 | What does "available" mean while another driver is deciding? | **Available** = slot open + no active appointment (`v_slot_availability`). A PENDING request does **not** remove the slot. Other drivers still see it and can request it, and their requests join the same window. The slot becomes OCCUPIED only when the decision books it. | Contest instead of first-come. A truck with higher priority that asks a few seconds later can still win. | Trace D5: with SHP1006, SHP1012 and SHP1013 PENDING on SLOT-JAI-019, `slot_options(DRV012)` still lists SLOT-JAI-019 first. All three requests share `decide_after = 04:10:10Z`. `resolve_slot` at t0+5 s decides nothing (all still PENDING). State needed: `slot_requests(status, decide_after)` ([app_schema.sql:14-27](../src/setuhaul/db/app_schema.sql#L14-L27)) and one PENDING request per shipment ([app_schema.sql:30-31](../src/setuhaul/db/app_schema.sql#L30-L31)). |
| 6 | When does an option become a hold, request, reservation, confirmed booking? | See the state table below. | Showing ≠ reserving. A driver's "yes" ≠ booked. | Trace D5/D7; [writes.py:33](../src/setuhaul/db/writes.py#L33). |
| 7 | How are simultaneous requests ordered when capacity is short? | Ordered criteria, first difference decides: **(1) already at the facility** (AT_GATE/WAITING) → **(2) priority** CRITICAL > HIGH > NORMAL > LOW → **(3) earlier original appointment** (having one beats none) → **(4) arrival order** (`request_seq`, unique, so no ties). Only requests that pass feasibility at submit time enter. The winner is re-checked when booked; if that fails, the next in line gets it. | Deterministic and explainable. Each loser is told which criterion decided. | [priority.py:29-52](../src/setuhaul/services/priority.py#L29-L52), [contention.py:95-141](../src/setuhaul/services/contention.py#L95-L141). Trace D7, all requests for SLOT-JAI-019 (D2 12:00): **SHP1006** HIGH → **WON**, `APT-8F42569BE1 CONFIRMED`. **SHP1012** NORMAL → LOST "another truck was ranked ahead on: priority", offered SLOT-JAI-006. **SHP1013** NORMAL → LOST, same reason, offered SLOT-JAI-006. **SHP1014** CRITICAL and **SHP1009** CRITICAL → refused at request: `"unload needs 75 min, slot is 60 min"`. Their `slot_options` returns no options and opens a NO_VALID_SLOT hand-off. Both losers were offered the **same** next slot (see [gaps.md](gaps.md)). |
| 8 | (Optional) Facility-level recalculation | **Not attempted.** | — | Allocation is per slot. Nothing re-plans the whole facility. |
| 9 | Stale options, cancellations, duplicate messages, retries | See the four replayed cases below. | Every write path is idempotent or re-checked under the write lock. | Trace D9. |
| 10 | No feasible slot | Python decides there is none, opens a **HANDOFF** escalation (deduplicated per shipment), and blocks slot requests for that shipment until support resolves it. | A human must find a manual slot. The agent must not keep offering. | Live end-to-end run: [04_scenario_escalation.md](04_scenario_escalation.md). Trace D10 below. |
| 11 | Preferred slot not granted | Two refusal paths: (a) lost the contest → fixed notification with reason and next slot; (b) slot invalid at request time → error with the rule that failed. | Plain words, always with a reason, always with a next step. | Trace D7 / D11, below. |
| 12 | Which decisions need human approval/takeover? | See the table below. | — | [escalation.py:26-31](../src/setuhaul/services/escalation.py#L26-L31), [escalation.py:49-57](../src/setuhaul/services/escalation.py#L49-L57). |
| 13 | How do you prove no double-booking? | Two layers: BEGIN IMMEDIATE + feasibility re-check, and the partial unique index as backstop. Proven by a pytest race (20 rounds) and a 50-round, 7-contender repeat in three modes, all passing. | — | [05_integrity_proof.md](05_integrity_proof.md); [evidence/race_repeat_output.txt](evidence/race_repeat_output.txt). |

---

## #6 — Booking states

| State | Entered by | Actor | TTL | What the driver sees |
|---|---|---|---|---|
| **Shown option** | `slot_options` | Python tool (agent calls it) | One turn (`shown_slots` is per-request, [context.py:17-19](../src/setuhaul/tools/context.py#L17-L19)). Nothing is reserved. | Up to 3 slots as buttons, built from tool data, never from LLM text. |
| **Hold** | — | — | — | **NOT BUILT YET.** Nothing locks a slot for one driver while they think. |
| **Request** (`slot_requests.status = PENDING`) | `request_slot` after the driver picks | Agent tool on the driver's consent; Python validates feasibility | The contest window: 10 s from the slot's first request, shared by later ones | Tool tells the LLM: *"Request received. Other trucks may want this slot. Tell the driver the decision will appear here as a notification in a few seconds…"* ([driver_tools.py:115-117](../src/setuhaul/tools/driver_tools.py#L115-L117)) |
| **Reservation awaiting warehouse** (`PENDING_CONFIRMATION`) | — | — | — | **NOT BUILT YET.** The seed uses it (APT1013A, APT1014A). This app writes `CONFIRMED` directly ([writes.py:33](../src/setuhaul/db/writes.py#L33)). |
| **Confirmed booking** (`appointments.CONFIRMED`, `booking_source = DRIVER_CHAT`) + request **WON** | `resolve_slot` when the window closes | Python (`contention._decide`) | Until rebooked or cancelled | `✅ Confirmed: dock D2, 12:00–13:00 is booked for shipment SHP1006.` |
| **Not booked** (request **LOST**/**FAILED**) | `resolve_slot` | Python | Final; the driver may request the offered slot | `❌ Not booked: … Reason: … Next valid slot: …` |
| **Escalated** (HANDOFF open) | `slot_options` with nothing feasible, losing with nothing to offer, or `report_emergency` | Python; the LLM can only trigger EMERGENCY, through a tool with no free-text argument | Until support resolves it | Slot requests refused: *"Our support team is handling this delivery now…"* |

## #9 — Four replayed cases (trace D9)

| Case | What we did | Actual result |
|---|---|---|
| **Stale option** | After SHP1006 won SLOT-JAI-019, DRV012 requested it again | `{"error": "SLOT-JAI-019 can't be booked: slot is occupied"}`. The feasibility check runs again inside the write transaction. |
| **Cancellation frees capacity** | SHP1006 moved from APT1006 to 12:00 | `APT1006 \| SLOT-JAI-045 \| CANCELLED \| 0 \| Rebooked to SLOT-JAI-019 via driver chat`, and SLOT-JAI-045 (D4 10:00) is `AVAILABLE` again |
| **Duplicate message (THR001 / THR009)** | Replayed the seed text through `chat.record_driver_message` | Same external id, same thread, sent twice → first `is_retry=False`, second `is_retry=True` (agent not re-run, [runner.py:51-53](../src/setuhaul/agent/runner.py#L51-L53)). **Same text with a different id in THR009 → `is_retry=False`: not caught.** In the seed, MSG015 has a different id (`wa-9009` vs `wa-9001`) in a different thread, so the dedupe key `(thread_id, external_message_id)` cannot match. **NOT BUILT YET**: content- or exception-level dedupe like the seed's `driver_exceptions.dedupe_key`. |
| **Retries** | Same `request_slot` twice; `resolve_slot` twice; `book_slot` again | Second request returns the same PENDING row (still one row, seq 4). Notifications stay at 3 → 3 after two extra `resolve_slot` calls (`UNIQUE(request_seq)` + nothing left PENDING). `book_slot` again → *"returns existing APT-8F42569BE1 (retry, nothing written)"* ([booking.py:64-65](../src/setuhaul/services/booking.py#L64-L65)). |

## #10 — No feasible slot: SHP1015 / THR005

**Live run** (clock 16:30; full write-up in [04_scenario_escalation.md](04_scenario_escalation.md)).
Driver: *"Evening traffic. ETA 6:30. Can the reefer unload tonight?"* → `my_shipment_status` →
`record_eta(18:30)` → `slot_options` returns this fixed text
([driver_tools.py](../src/setuhaul/tools/driver_tools.py), `HANDOFF_MESSAGE`):

> No valid slot is open. Support has this delivery. Do not offer or request slots for it. Tell the driver our support team has been told and will contact them. You can still answer questions about the shipment.

What the LLM actually told the driver:

> There are no open slots for unloading tonight. Our support team has been informed and will contact you soon about this delivery. Let me know if you have any other questions.

When the dead end comes from **losing a contest**, the driver gets this fixed notification
instead ([contention.py:212](../src/setuhaul/services/contention.py#L212)):

> No other slot is open right now. Our support team has been told and will contact you.

Hand-off record (live run):

| escalation_id | driver | thread | shipment | level | category | severity | status | dedupe_key | summary |
|---|---|---|---|---|---|---|---|---|---|
| 1 | DRV015 | THR005 | SHP1015 | HANDOFF | NO_VALID_SLOT | HIGH | OPEN | NO_VALID_SLOT:shipment:SHP1015 | Mohammed Salim (DRV015), shipment SHP1015 (HIGH). No valid dock slot is open for this load (no feasible slot after ETA 18:30). Needs a manual slot. |

Deterministic checks (trace D10, at 09:40): a second `slot_options` call opened no second ticket.
A later `request_slot` returned
`"Our support team is handling this delivery now, so I can't request a slot. They will contact you."`

## #11 — Two refusals, as sent

1. **Lost the contest** (notification, sent verbatim, trace D7):
   > ❌ Not booked: dock D2, 12:00–13:00. Reason: another truck was ranked ahead on: priority. Next valid slot: dock D1, 13:00–14:00. Tap it below or reply 'yes' to request it.
2. **Slot not valid for this truck.** Live run ([chat 04](evidence/chats/04_refusal_invalid_slot.md)):
   DRV012 *"Reaching at 11:10. Please request slot SLOT-JAI-061 for me."* The model called
   `my_shipment_status`, `record_eta(11:10)` and `slot_options`. It did **not** call `request_slot`,
   because SLOT-JAI-061 was not in the options. It replied:
   > You asked for slot SLOT-JAI-061, but it's not available. I can request one of these for you: SLOT-JAI-019 at dock D2 from 12:00 to 13:00, SLOT-JAI-006 at dock D1 from 13:00 to 14:00, or SLOT-JAI-020 at dock D2 from 13:00 to 14:00. Which one do you want?

   It gives no reason ("not available" rather than "D5 is a reefer dock"), and it shows slot ids.
   Both are noted in [gaps.md](gaps.md). Had `request_slot` been called, Python's refusal would
   have been (trace D11):
   > SLOT-JAI-061 can't be booked: needs a standard dock, D5 is reefer

## #12 — Human approval and takeover

| Trigger | Level | Why | Who acts |
|---|---|---|---|
| Driver reports an emergency (`report_emergency`) | HANDOFF, CRITICAL | People or cargo may be at risk | Support team, via `/support/escalations` ([api/main.py:201](../src/setuhaul/api/main.py#L201), resolve at [:214](../src/setuhaul/api/main.py#L214)) |
| No feasible slot / lost with nothing to offer | HANDOFF, severity follows load priority (CRITICAL→CRITICAL, HIGH→HIGH, else MEDIUM) | Needs a manual slot | Support team |
| Message looks like prompt injection | REVIEW, LOW (does not block) | A heuristic with expected false positives | Support team |
| 2 fallback replies in a row in one chat | REVIEW, MEDIUM | Driver stuck without help | Support team |
| Start after 21:00 (RULE005) | — | Facility rule | **NOT BUILT YET** |
| Unload longer than the slot | — | Today this is a hard rejection, not an approval. Approving it would need the *next* slot on the same dock to be free too, otherwise the overrun lands on another truck's booking. That two-slot check and an approver aren't built, so rejecting (and handing to support when nothing fits) is the safe default. | **NOT BUILT YET** (approval flow) |
| Warehouse confirmation of a booking | — | Warehouse owns the dock | **NOT BUILT YET** |
