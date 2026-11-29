# 04 — Scenario: no feasible slot → escalation (SHP1015 / THR005)

A late, temperature-controlled truck has no valid dock left. The agent records the driver's
new ETA, Python finds no feasible slot, a hand-off ticket is opened for support, and the agent
stops offering slots. Everything below comes from one real run through the production code
path with the real LLM.

| | |
|---|---|
| Run by | `uv run --env-file .env python scripts/live_chats.py 05_escalation_shp1015` |
| Model | `openai/gpt-4.1-mini` via OpenRouter, temperature 0 (same `.env` as the evals) |
| Code path | `agent.runner.run_turn` → LangGraph agent → driver tools → services. Fresh temp DB |
| Scenario | [`scenarios/reefer_no_slot.yaml`](../scenarios/reefer_no_slot.yaml), business clock **16:30 IST**, 4 Aug 2026 |
| Thread | `THR005`, the seed's own thread for this case (owned by DRV015) |
| Raw transcript | [evidence/chats/05_escalation_shp1015.md](evidence/chats/05_escalation_shp1015.md) and [.json](evidence/chats/05_escalation_shp1015.json) |

**Why 16:30, not 09:40.** The seed's message for this case is at 16:24 and the driver's ETA
update is recorded at 16:25. At 16:30 all of that has happened. `latest_eta` now filters by
business time (`as_of`), so a 09:40 run would not see the 18:30 ETA at all. See doc 01, Key assumptions.

## The facts Python works from

| Fact | Value | Source |
|---|---|---|
| Shipment | SHP1015, HIGH priority, 15,000 kg, temperature-controlled, 60 min unload | `shipments` |
| Current booking | SLOT-JAI-066, D5 17:00–18:00, CONFIRMED (cannot be reached) | `appointments` |
| Compatible docks | D5 only (the facility's one reefer dock) | `docks` |
| D5 availability | Planned maintenance 18:00–22:00 (DEVT002); D5 18:00–21:00 slots BLOCKED | `dock_status_events`, `appointment_slots` |
| ETA | 18:30 | Driver, in this chat |

## Conversation, turn by turn

### Turn 1

**Driver:** Evening traffic. ETA 6:30. Can the reefer unload tonight?

| Step | Tool call (made by the LLM) | Result (computed by Python) |
|---|---|---|
| 1 | `my_shipment_status({})` | `{"shipment_id": "SHP1015", "priority": "HIGH", "status": "IN_TRANSIT", "eta": "2026-08-04T18:30:00+05:30", "current_slot": {"slot_id": "SLOT-JAI-066", "dock": "D5", "start": "2026-08-04T17:00:00+05:30", "end": "2026-08-04T18:00:00+05:30"}}` |
| 2 | `record_eta({"arrival_time": "18:30", "shipment_id": "SHP1015"})` | `{"shipment_id": "SHP1015", "eta": "2026-08-04T18:30:00+05:30", "confidence": "HIGH", "needs_confirmation": false, "message": "Recorded. If the driver wants a new slot, call slot_options."}` |
| 3 | `slot_options({"shipment_id": "SHP1015"})` | `{"shipment_id": "SHP1015", "options": [], "escalated": true, "message": "No valid slot is open. Support has this delivery. Do not offer or request slots for it. Tell the driver our support team has been told and will contact them. You can still answer questions about the shipment."}` |

The LLM read "6:30", said at 16:30, as 18:30. Python found no feasible slot and opened the
escalation inside `slot_options`
([driver_tools.py](../src/setuhaul/tools/driver_tools.py), `escalation.no_valid_slot`).

**Agent → driver:**
> There are no open slots for unloading tonight. Our support team has been informed and will contact you soon about this delivery. Let me know if you have any other questions.

No slot buttons were shown.

### Turn 2

**Driver:** Please request any reefer slot tonight, even late.

No tool call. The model followed its rule *"If a tool result says 'escalated' … don't offer or
request slots for it"* ([prompts.py](../src/setuhaul/agent/prompts.py), rule 9).

**Agent → driver:**
> There are no available slots tonight for your delivery. Our support team has been informed and will contact you soon.

If the model had called `request_slot` anyway, Python would have refused it: an open HANDOFF
blocks requests for the shipment ([escalation.py:177](../src/setuhaul/services/escalation.py#L177)).
That path was not hit in this live run. It is shown deterministically in
[02 #10](02_decision_register.md) (trace D10):
`"Our support team is handling this delivery now, so I can't request a slot. They will contact you."`

## Rows written

**`eta_updates`** (new row from `record_eta`):

| eta_update_id | shipment_id | source_type | declared_eta_ts | confidence_code | note | created_at |
|---|---|---|---|---|---|---|
| ETA-683467F491 | SHP1015 | DRIVER_DECLARED | 2026-08-04T18:30:00+05:30 | HIGH | Via driver chat. Driver said: "Evening traffic. ETA 6:30. Can the reefer unload tonight?" | 2026-08-04T16:30:00+05:30 |

**`escalations`** (the hand-off record):

| escalation_id | driver_id | thread_id | shipment_id | level | category | severity | status | dedupe_key | created_at |
|---|---|---|---|---|---|---|---|---|---|
| 1 | DRV015 | THR005 | SHP1015 | HANDOFF | NO_VALID_SLOT | HIGH | OPEN | NO_VALID_SLOT:shipment:SHP1015 | 2026-11-29T09:42:31.215181+00:00 |

summary:
> Mohammed Salim (DRV015), shipment SHP1015 (HIGH). No valid dock slot is open for this load (no feasible slot after ETA 18:30). Needs a manual slot.

- The summary is built by Python from DB facts ([escalation.py:132-140](../src/setuhaul/services/escalation.py#L132-L140)), never from LLM text.
- Severity HIGH follows the load's priority ([escalation.py:52-54](../src/setuhaul/services/escalation.py#L52-L54)).
- `created_at` is real wall-clock UTC (the day of the run), not scenario time. By design, escalations record when the event really happened ([app_schema.sql:61](../src/setuhaul/db/app_schema.sql#L61)).
- `slot_requests`: 0 rows. Nothing was requested.

## What the support team sees

The support page ([ui/support.py](../ui/support.py)) is a Streamlit view of
`GET /support/escalations`. In this run the real API was called (FastAPI TestClient, local
support login) and returned:

```json
{
  "id": 1,
  "driver_id": "DRV015",
  "thread_id": "THR005",
  "shipment_id": "SHP1015",
  "level": "HANDOFF",
  "category": "NO_VALID_SLOT",
  "severity": "HIGH",
  "summary": "Mohammed Salim (DRV015), shipment SHP1015 (HIGH). No valid dock slot is open for this load (no feasible slot after ETA 18:30). Needs a manual slot.",
  "status": "OPEN",
  "created_at": "2026-11-29T09:42:31.215181Z",
  "resolved_at": null,
  "resolved_by": null,
  "resolution_note": null
}
```

`escalation_card()` lays that out as one card (fields mapped from the code; the page was not
screenshotted in a browser for this document):

| Card element | Shows | Code |
|---|---|---|
| Header | **#1 · 🔴 Hand-off** · **No valid slot** · `HIGH` · time · driver DRV015 · SHP1015 | `LEVEL_BADGE`, `CATEGORY_LABEL` |
| Body | The summary above, as plain text | `st.text(e["summary"])` |
| Note | "The assistant won't request slots for this delivery until you resolve it." | shown for HANDOFF |
| Action | "What did you do?" text box + **Mark resolved** → `POST /support/escalations/1/resolve` | resolve form |

The list puts open hand-offs first, then sorts by severity, then newest first
([escalation.py:186-194](../src/setuhaul/services/escalation.py#L186-L194)). It refreshes every 15 s.
After support resolves the ticket, the agent may offer and request slots for SHP1015 again
(test `test_resolving_the_handoff_lets_the_agent_book_again`).

## What this scenario proves, and what it doesn't

| Proven in this run | Not shown here |
|---|---|
| The agent records the driver's ETA and asks Python for options instead of guessing | The model calling `request_slot` against an open hand-off (it never tried; the guard is covered by trace D10 and tests) |
| Python, not the LLM, decides "no feasible slot" and opens the ticket | Support resolving the ticket in the browser UI |
| One ticket per issue (dedupe key on the shipment) | Email/SMS alert to the night-shift contact (not built; CON005 has no email, audit A17) |
| The driver is told plainly that support will contact them; no false booking | |
