# 01 — Problem Definition and Data Audit

Sources: the code on this branch, the seed DB `data/seed/setuhaul_freight_operations.db`, and runs
recorded in [evidence/](evidence/). Rebuilt audit: [`src/setuhaul/audit.py`](../src/setuhaul/audit.py),
raw output: [evidence/audit_output.txt](evidence/audit_output.txt).

---

## Part A — Problem Definition Sheet

**Problem.** Late drivers message SetuHaul to move their dock slot. Today that runs through
manual chat and phone calls. Two coordinators can promise the same slot. Slots that late trucks
can no longer reach stay held, so the warehouse loses usable capacity. When nothing fits, there is
no clear owner.

| User | What they need during an exception |
|---|---|
| Driver | A quick, correct answer from their phone: which slots they can still make, and a clear *booked* or *not booked* with the reason. |
| Warehouse / dock supervisor | Bookings that obey dock type, weight, reefer and timing rules. No double-booked dock. Visibility of what changed. |
| Ops / control tower | Early hand-off of cases the system cannot solve (no valid slot, emergency) with a summary, and a trail of who decided what. |

**Goal and success measures**

| Measure | How this prototype checks it |
|---|---|
| No double-booking | Partial unique index + BEGIN IMMEDIATE re-check. 50/50 race rounds pass in 3 modes ([05](05_integrity_proof.md)). |
| No invented answers | Slots come only from `slot_options` (Python). Buttons are built from tool data. A reply that says "booked" with no WON request is replaced ([guardrails.py:52](../src/setuhaul/services/guardrails.py#L52)). |
| Escalation when infeasible | No feasible slot → HANDOFF escalation, and slot requests are blocked until support resolves it (trace D10). |
| Driver gets confirmed/declined with reason | Fixed notification templates from [contention.py:205-212](../src/setuhaul/services/contention.py#L205-L212) (trace D7). |

**In scope (built):** email login linked to a driver by phone, plus **Amazon Cognito passwordless
email-OTP login** (`AUTH_MODE=cognito`: `USER_AUTH` + `EMAIL_OTP`, access tokens verified against
the pool's JWKS, refresh and revoke). Chat history, input cleaning, FastAPI backend, LangGraph
tool-calling agent, recording the ETA a driver states in chat (with confidence), slot
feasibility, contest-window allocation by priority, race-safe booking, escalation to a support
page, Streamlit UI. **AWS hosting**, all defined in CDK: one EC2 t4g.small running Docker
Compose, SQLite on its own EBS disk, CloudFront HTTPS, ECR images, Secrets Manager, and Cognito
pools per environment. 259 automated tests, plus a 9-case eval suite on the real model. Source:
[level-2.md](level-2.md) decisions D1, D2, D7 and steps 1–14.

**Out of scope / not built:** warehouse approval step (bookings are written `CONFIRMED`
directly), hold expiry, after-21:00 rule (RULE005), dock-event checks beyond slot status,
facility-wide re-planning, replay of the seed chats, email/SMS delivery. See [gaps.md](gaps.md).

**Data given** (18 tables; counts from `SELECT COUNT(*)` on the seed, saved in
[evidence/row_counts.txt](evidence/row_counts.txt)):

| Group | Table (rows) |
|---|---|
| Reference | carriers (4), drivers (15), vehicle_types (5), vehicles (15), facilities (2), docks (9), facility_contacts (5), facility_rules (6) |
| Operations | shipments (21), eta_updates (12), appointment_slots (106), appointments (20), dock_status_events (3), facility_checkins (5) |
| Conversation | chat_threads (12), chat_messages (20), driver_exceptions (10), operational_messages (5) |

**Key assumptions**
- Snapshot date 4 Aug 2026, timezone Asia/Kolkata. Timestamps are stored with `+05:30`.
- "Now" is an explicit clock: `APP_CLOCK = 2026-08-04T09:40:00+05:30` from config and the scenario
  ([clock.py:41](../src/setuhaul/clock.py#L41)). Code never calls `datetime.now()` for business rules.
  The contest window uses a separate real UTC clock ([contention.py:3-5](../src/setuhaul/services/contention.py#L3-L5)).
- **ETAs are read as of business now.** `latest_eta` ignores `eta_updates` rows created after the
  clock, so audit A10 no longer affects decisions. At 09:40, SHP1015's ETA is its planned 17:30;
  its 18:30 update counts only from 16:25.
- **Appointment states cannot be read "as of".** The seed stores only each appointment's
  current status, with no history, so changes dated after the clock still apply (audit A21). In
  the 09:40 demo (`two_drivers_one_slot`), the contested SLOT-JAI-019 is free because of
  APT1018's NO_SHOW stamped 12:35. We accept this for the demo and state it here. The escalation
  scenario (doc 04) runs at **16:30** (`reefer_no_slot`), when every seed event it touches has
  already happened.
- The seed DB is read-only. Scenarios load into a working copy (`data/app.db`).
- Slot status already includes dock events (spec assumption A6). The audit (A01, A20) shows where
  this assumption is weak.

---

## Part B — Data Audit

The brief text does not list A01–A14. These IDs are ours, numbered from the checks in
`audit.py`. Each row's SQL and actual result rows are pasted in full in the
[appendix](#appendix--proof-queries-and-actual-rows). Checks with 0 rows are kept as guards for
what the two unique indexes do **not** cover (overlaps, compatibility, dock events).

| ID | Issue | Why it matters for booking | Result rows (actual) | How the system handles it |
|---|---|---|---|---|
| A01 | Open slot during a dock breakdown window | Bookable-looking slot on a broken dock | 1: SLOT-JAI-030 (D3 09:00–10:00) open while DEVT001 breakdown runs 09:15–13:00 | Partly. `check_slot` reads only slot status, not dock events ([slots.py:29](../src/setuhaul/services/slots.py#L29)). This slot is rejected only because it starts before "now". |
| A02 | Active appointment on a blocked slot | Driver holds a booking on a dock that is down | 0 | Guard only. New bookings reject non-AVAILABLE slots. |
| A03 | Load heavier than its booked dock | Dock can't take the truck | 2: APT1014A (21 t on D1, 20 t limit), APT1005 (20.5 t on D3) | New bookings: weight rule ([slots.py:40](../src/setuhaul/services/slots.py#L40)). Existing bookings are **not** re-checked. |
| A04 | Unload longer than booked slot | Overruns into the next truck | 4: APT1002 (70/60), APT1005 (75/60), APT1009 (75/60), APT1014A (75/60) | New bookings are rejected if unload > slot ([slots.py:45](../src/setuhaul/services/slots.py#L45)). Effect: CRITICAL SHP1009/SHP1014 get **no** standard slot and are escalated (trace D7). |
| A05 | Current appointment unreachable after latest ETA | Slot is held but will be missed | 6: SHP1015 +90, SHP1006 +80, SHP1017 +45, SHP1014 +25, SHP1004 +20, SHP1005 +5 min | Not detected proactively. Freed only when that driver rebooks (old appointment set CANCELLED, trace D9). |
| A06 | Slots at/after 21:00 vs RULE005 | Starts that need manual approval | 5: 21:00 slots on D1–D5 (D5 already BLOCKED) | **Not built**: no RULE005 check (out of scope in CLAUDE.md). |
| A07 | Overlapping slots on one dock | Index only blocks *exact* duplicates | 0 | Guard only. Not checked in code. |
| A08 | Live shipment no dock can take | No search can succeed | 0 | `slot_options` escalates when nothing is feasible ([driver_tools.py:71](../src/setuhaul/tools/driver_tools.py#L71)). |
| A09 | Dock type contradicts RULE003/RULE004 | Rule and shipment data disagree | 0 | Code trusts `required_dock_type` + reefer flag + weight. Does not read the rules table. |
| A10 | ETA update created after 09:40 snapshot | A "future" ETA is used today | 3: ETA009 (09:45), ETA012 (09:55), ETA010 (16:25) | **Handled**: `latest_eta(…, as_of)` ignores updates created after business now. At 09:40, SHP1015 → planned 17:30; at 16:30 → 18:30 (trace D3, [tests/test_eta.py](../tests/test_eta.py)). The data still needs fixing at source. |
| A11 | `shipments.latest_eta_ts` vs eta_updates | Two sources of truth | 0 | Code reads `v_latest_eta` only. |
| A12 | Low-confidence ETA | Booking against a guess | 2: SHP1013 ("late by one hour"), SHP1017 (12:30–13:00) | Partly. ETAs recorded from chat get LOW for vague phrasing, and the agent then confirms the time before requesting (live chat 03). Confidence still does not affect feasibility or ranking. |
| A13 | Driver with 2 live shipments | Ambiguous message | 4: DRV003, DRV004, DRV006, DRV007 | `choose_shipment`: picks the single on-road shipment, else asks (`needs_choice`) ([shipments.py:19](../src/setuhaul/services/shipments.py#L19)). Trace D2. |
| A14 | Thread with no shipment | Nothing to look up | 1: THR010 (DRV004) | Same as A13: shipment chosen by tool, never by the LLM. |
| A15 | Duplicate WhatsApp thread/message | Double processing | 1: SHP1006 in THR001 + THR009, MSG015 `wa-9009` flagged | Same id in the same thread → ignored. Same text, new id, other thread → **not caught** (trace D9). |
| A16 | Operational email QUEUED/FAILED | Unsent ≠ confirmed | 2: OM002 QUEUED (APT1013A pending), OM004 FAILED (APT1015A) | Not read by the app. Its own outcomes go to a `notifications` outbox written in the decision transaction. |
| A17 | Contact with no email | Hand-off can't be emailed | 1: CON005 GGN night shift ("Vacant Position") | Not used. Escalations go to the support page, not email. |
| A18 | NO_SHOW while shipment still ASSIGNED | Shipment looks plannable, no booking | 1: APT1018 / SHP1018, 0 active appointments | Treated as an open shipment with no slot. Driver can request a new one. |
| A19 | Cancelled shipment with chat | Dead load gets slot answers | 1: SHP1019 / THR012 | Cancelled shipments are excluded from `open_shipments_for_driver` ([queries.py:19](../src/setuhaul/db/queries.py#L19)). |
| A20 | Dock ACTIVE during a breakdown | `docks.dock_status` says fine | 1: D3 ACTIVE, DEVT001 09:15–13:00 | Relies on slots 10:00–12:00 being BLOCKED in the seed. See A01. |
| A21 | Appointment change after 09:40 snapshot | Future no-shows free slots early | 6: APT1016A, APT1014A, APT1017, APT1019, APT1018 (NO_SHOW at 12:35), APT1015A | **Gap**: the demo's contested slot SLOT-JAI-019 is free only because APT1018's 12:35 NO_SHOW is already in the data. |

**What the two unique indexes do not cover** (asked by the brief): overlapping slots (A07, 0 rows),
dock events vs open slots (A01, 1 row), weight vs dock (A03, 2 rows), unload vs slot length
(A04, 4 rows), and anything about time. None of these is a uniqueness rule, so they must be
enforced in code at booking time and re-checked for existing bookings.

---

## Appendix — proof queries and actual rows

Generated from `setuhaul.audit.CHECKS` and executed against the seed DB, so each SQL block is
exactly what produced the rows under it.

### A01 — Open slot during a dock breakdown or maintenance window

```sql
SELECT sl.slot_id, d.dock_code, sl.slot_start_ts, sl.slot_end_ts, sl.slot_status,
       e.dock_event_id, e.event_type, e.event_start_ts, e.event_end_ts
FROM appointment_slots sl
JOIN docks d ON d.dock_id = sl.dock_id
JOIN dock_status_events e ON e.dock_id = sl.dock_id
WHERE e.event_type IN ('BREAKDOWN','MAINTENANCE')
  AND sl.slot_status = 'OPEN'
  AND julianday(sl.slot_start_ts) < julianday(COALESCE(e.event_end_ts, '9999-12-31'))
  AND julianday(sl.slot_end_ts)   > julianday(e.event_start_ts)
ORDER BY sl.slot_start_ts
```

**Actual result: 1 row(s)**

| slot_id | dock_code | slot_start_ts | slot_end_ts | slot_status | dock_event_id | event_type | event_start_ts | event_end_ts |
|---|---|---|---|---|---|---|---|---|
| SLOT-JAI-030 | D3 | 2026-08-04T09:00:00+05:30 | 2026-08-04T10:00:00+05:30 | OPEN | DEVT001 | BREAKDOWN | 2026-08-04T09:15:00+05:30 | 2026-08-04T13:00:00+05:30 |

### A02 — Active appointment on a slot blocked by a dock event

```sql
SELECT a.appointment_id, a.shipment_id, a.appointment_status, sl.slot_id, d.dock_code,
       sl.slot_start_ts, sl.slot_status, sl.block_reason
FROM appointments a
JOIN appointment_slots sl ON sl.slot_id = a.slot_id
JOIN docks d ON d.dock_id = sl.dock_id
WHERE a.appointment_status IN ('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS') AND sl.slot_status <> 'OPEN'
ORDER BY sl.slot_start_ts
```

**Actual result: 0 row(s)**

### A03 — Load heavier than the dock it is booked on (e.g. 20 t docks D1/D3)

```sql
SELECT a.appointment_id, s.shipment_id, s.load_weight_kg, d.dock_code,
       d.max_vehicle_weight_kg, a.appointment_status
FROM appointments a
JOIN shipments s ON s.shipment_id = a.shipment_id
JOIN appointment_slots sl ON sl.slot_id = a.slot_id
JOIN docks d ON d.dock_id = sl.dock_id
WHERE a.appointment_status IN ('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS') AND s.load_weight_kg > d.max_vehicle_weight_kg
```

**Actual result: 2 row(s)**

| appointment_id | shipment_id | load_weight_kg | dock_code | max_vehicle_weight_kg | appointment_status |
|---|---|---|---|---|---|
| APT1014A | SHP1014 | 21000 | D1 | 20000 | PENDING_CONFIRMATION |
| APT1005 | SHP1005 | 20500 | D3 | 20000 | CONFIRMED |

### A04 — Expected unload longer than the slot it is booked on

```sql
SELECT a.appointment_id, s.shipment_id, s.expected_unload_min,
       CAST(ROUND((julianday(sl.slot_end_ts) - julianday(sl.slot_start_ts)) * 1440) AS INTEGER)
           AS slot_min,
       d.dock_code, sl.slot_start_ts, a.appointment_status
FROM appointments a
JOIN shipments s ON s.shipment_id = a.shipment_id
JOIN appointment_slots sl ON sl.slot_id = a.slot_id
JOIN docks d ON d.dock_id = sl.dock_id
WHERE a.appointment_status IN ('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS')
  AND s.expected_unload_min >
      ROUND((julianday(sl.slot_end_ts) - julianday(sl.slot_start_ts)) * 1440)  -- float: 59.9999 -> 60
ORDER BY s.shipment_id
```

**Actual result: 4 row(s)**

| appointment_id | shipment_id | expected_unload_min | slot_min | dock_code | slot_start_ts | appointment_status |
|---|---|---|---|---|---|---|
| APT1002 | SHP1002 | 70 | 60 | D2 | 2026-08-04T08:00:00+05:30 | IN_PROGRESS |
| APT1005 | SHP1005 | 75 | 60 | D3 | 2026-08-04T09:00:00+05:30 | CONFIRMED |
| APT1009 | SHP1009 | 75 | 60 | D4 | 2026-08-04T11:00:00+05:30 | CONFIRMED |
| APT1014A | SHP1014 | 75 | 60 | D1 | 2026-08-04T11:00:00+05:30 | PENDING_CONFIRMATION |

### A05 — Current appointment the truck can no longer reach after its latest ETA

```sql
SELECT s.shipment_id, a.appointment_id, a.appointment_status, sl.slot_start_ts,
       le.effective_eta_ts, le.eta_source, le.eta_confidence,
       CAST(ROUND((julianday(le.effective_eta_ts) - julianday(sl.slot_start_ts)) * 1440) AS INTEGER)
           AS late_by_min
FROM appointments a
JOIN shipments s ON s.shipment_id = a.shipment_id
JOIN appointment_slots sl ON sl.slot_id = a.slot_id
JOIN v_latest_eta le ON le.shipment_id = s.shipment_id
WHERE a.is_current = 1 AND a.appointment_status IN ('PENDING_CONFIRMATION','CONFIRMED')
  AND julianday(le.effective_eta_ts) > julianday(sl.slot_start_ts)
ORDER BY late_by_min DESC
```

**Actual result: 6 row(s)**

| shipment_id | appointment_id | appointment_status | slot_start_ts | effective_eta_ts | eta_source | eta_confidence | late_by_min |
|---|---|---|---|---|---|---|---|
| SHP1015 | APT1015A | CONFIRMED | 2026-08-04T17:00:00+05:30 | 2026-08-04T18:30:00+05:30 | DRIVER_DECLARED | HIGH | 90 |
| SHP1006 | APT1006 | CONFIRMED | 2026-08-04T10:00:00+05:30 | 2026-08-04T11:20:00+05:30 | DRIVER_DECLARED | HIGH | 80 |
| SHP1017 | APT1017 | CONFIRMED | 2026-08-04T12:00:00+05:30 | 2026-08-04T12:45:00+05:30 | DRIVER_DECLARED | LOW | 45 |
| SHP1014 | APT1014A | PENDING_CONFIRMATION | 2026-08-04T11:00:00+05:30 | 2026-08-04T11:25:00+05:30 | DRIVER_DECLARED | HIGH | 25 |
| SHP1004 | APT1004 | CONFIRMED | 2026-08-04T09:00:00+05:30 | 2026-08-04T09:20:00+05:30 | DRIVER_DECLARED | HIGH | 20 |
| SHP1005 | APT1005 | CONFIRMED | 2026-08-04T09:00:00+05:30 | 2026-08-04T09:05:00+05:30 | DRIVER_DECLARED | HIGH | 5 |

### A06 — Open slots starting at or after the RULE005 last-new-start time (21:00)

```sql
SELECT sl.slot_id, sl.facility_id, d.dock_code, sl.slot_start_ts, sl.slot_status,
       r.rule_id, r.rule_value AS last_new_start
FROM appointment_slots sl
JOIN docks d ON d.dock_id = sl.dock_id
JOIN facility_rules r ON r.facility_id = sl.facility_id
     AND r.rule_type = 'LAST_NEW_START_TIME' AND r.active_flag = 1
WHERE substr(sl.slot_start_ts, 12, 5) >= r.rule_value
ORDER BY sl.slot_start_ts, d.dock_code
```

**Actual result: 5 row(s)**

| slot_id | facility_id | dock_code | slot_start_ts | slot_status | rule_id | last_new_start |
|---|---|---|---|---|---|---|
| SLOT-JAI-014 | FAC-JAI-01 | D1 | 2026-08-04T21:00:00+05:30 | OPEN | RULE005 | 21:00 |
| SLOT-JAI-028 | FAC-JAI-01 | D2 | 2026-08-04T21:00:00+05:30 | OPEN | RULE005 | 21:00 |
| SLOT-JAI-042 | FAC-JAI-01 | D3 | 2026-08-04T21:00:00+05:30 | OPEN | RULE005 | 21:00 |
| SLOT-JAI-056 | FAC-JAI-01 | D4 | 2026-08-04T21:00:00+05:30 | OPEN | RULE005 | 21:00 |
| SLOT-JAI-070 | FAC-JAI-01 | D5 | 2026-08-04T21:00:00+05:30 | BLOCKED | RULE005 | 21:00 |

### A07 — Overlapping slots on the same dock

```sql
SELECT a.dock_id, a.slot_id AS slot_a, a.slot_start_ts AS a_start, a.slot_end_ts AS a_end,
       b.slot_id AS slot_b, b.slot_start_ts AS b_start, b.slot_end_ts AS b_end
FROM appointment_slots a
JOIN appointment_slots b ON b.dock_id = a.dock_id AND a.slot_id < b.slot_id
WHERE julianday(a.slot_start_ts) < julianday(b.slot_end_ts)
  AND julianday(b.slot_start_ts) < julianday(a.slot_end_ts)
```

**Actual result: 0 row(s)**

### A08 — Shipment that no dock at its facility can take (type, reefer, weight)

```sql
SELECT s.shipment_id, s.destination_facility_id, s.load_weight_kg, s.required_dock_type,
       s.temperature_control_required
FROM shipments s
WHERE s.current_status IN ('ASSIGNED','IN_TRANSIT','WAITING','IN_DOCK')
  AND NOT EXISTS (
      SELECT 1 FROM docks d
      WHERE d.facility_id = s.destination_facility_id AND d.dock_status = 'ACTIVE'
        AND (s.required_dock_type = 'ANY' OR d.dock_type = s.required_dock_type)
        AND (s.temperature_control_required = 0 OR d.supports_refrigerated = 1)
        AND s.load_weight_kg <= d.max_vehicle_weight_kg)
```

**Actual result: 0 row(s)**

### A09 — Shipment's required_dock_type contradicts facility rules (RULE003 reefer, RULE004 > 25 t)

```sql
SELECT s.shipment_id, s.load_weight_kg, s.temperature_control_required, s.required_dock_type,
       CASE WHEN s.temperature_control_required = 1 AND s.required_dock_type <> 'REEFER'
                THEN 'reefer load not marked REEFER'
            WHEN s.load_weight_kg > CAST(r4.rule_value AS INTEGER) AND s.required_dock_type <> 'HEAVY'
                THEN 'over ' || r4.rule_value || ' kg but not marked HEAVY'
       END AS conflict
FROM shipments s
LEFT JOIN facility_rules r4 ON r4.facility_id = s.destination_facility_id
     AND r4.rule_type = 'HEAVY_DOCK_REQUIRED_KG' AND r4.active_flag = 1
WHERE s.current_status IN ('ASSIGNED','IN_TRANSIT','WAITING','IN_DOCK')
  AND ((s.temperature_control_required = 1 AND s.required_dock_type <> 'REEFER')
    OR (r4.rule_value IS NOT NULL AND s.load_weight_kg > CAST(r4.rule_value AS INTEGER)
        AND s.required_dock_type <> 'HEAVY'))
```

**Actual result: 0 row(s)**

### A10 — ETA update recorded after the snapshot clock (09:40)

```sql
SELECT eta_update_id, shipment_id, declared_eta_ts, confidence_code, created_at
FROM eta_updates
WHERE julianday(created_at) > julianday('2026-08-04T09:40:00+05:30')
ORDER BY created_at
```

**Actual result: 3 row(s)**

| eta_update_id | shipment_id | declared_eta_ts | confidence_code | created_at |
|---|---|---|---|---|
| ETA009 | SHP1014 | 2026-08-04T11:25:00+05:30 | HIGH | 2026-08-04T09:45:00+05:30 |
| ETA012 | SHP1017 | 2026-08-04T12:45:00+05:30 | LOW | 2026-08-04T09:55:00+05:30 |
| ETA010 | SHP1015 | 2026-08-04T18:30:00+05:30 | HIGH | 2026-08-04T16:25:00+05:30 |

### A11 — shipments.latest_eta_ts disagrees with the newest eta_updates row

```sql
SELECT s.shipment_id, s.latest_eta_ts AS shipments_column,
       le.effective_eta_ts AS v_latest_eta, le.eta_source
FROM shipments s
JOIN v_latest_eta le ON le.shipment_id = s.shipment_id
WHERE le.eta_source <> 'ORIGINAL_PLAN'
  AND julianday(s.latest_eta_ts) <> julianday(le.effective_eta_ts)
```

**Actual result: 0 row(s)**

### A12 — Low-confidence ETA (range or vague delay)

```sql
SELECT le.shipment_id, le.effective_eta_ts, le.eta_confidence, le.eta_note
FROM v_latest_eta le
WHERE le.eta_confidence = 'LOW'
```

**Actual result: 2 row(s)**

| shipment_id | effective_eta_ts | eta_confidence | eta_note |
|---|---|---|---|
| SHP1013 | 2026-08-04T11:00:00+05:30 | LOW | Driver said only: late by one hour. |
| SHP1017 | 2026-08-04T12:45:00+05:30 | LOW | Driver expects arrival between 12:30 and 13:00. |

### A13 — Driver with more than one live shipment

```sql
SELECT driver_id, COUNT(*) AS live_shipments,
       GROUP_CONCAT(shipment_id || ' (' || current_status || ')', ', ') AS shipments
FROM shipments
WHERE current_status IN ('ASSIGNED','IN_TRANSIT','WAITING','IN_DOCK')
GROUP BY driver_id HAVING COUNT(*) > 1
ORDER BY driver_id
```

**Actual result: 4 row(s)**

| driver_id | live_shipments | shipments |
|---|---|---|
| DRV003 | 2 | SHP1003 (WAITING), SHP1018 (ASSIGNED) |
| DRV004 | 2 | SHP1004 (WAITING), SHP1020 (ASSIGNED) |
| DRV006 | 2 | SHP1006 (IN_TRANSIT), SHP1021 (ASSIGNED) |
| DRV007 | 2 | SHP1007 (IN_TRANSIT), SHP1016 (IN_TRANSIT) |

### A14 — Chat thread with no shipment linked

```sql
SELECT thread_id, driver_id, thread_status, thread_intent, opened_at
FROM chat_threads WHERE shipment_id IS NULL
```

**Actual result: 1 row(s)**

| thread_id | driver_id | thread_status | thread_intent | opened_at |
|---|---|---|---|---|
| THR010 | DRV004 | WAITING_FOR_DRIVER | UNKNOWN | 2026-08-04T09:31:00+05:30 |

### A15 — Duplicate delay threads / messages for the same shipment (WhatsApp retry)

```sql
SELECT t.driver_id, t.shipment_id, t.thread_intent,
       GROUP_CONCAT(t.thread_id, ', ') AS threads,
       (SELECT GROUP_CONCAT(m.chat_message_id || ' ext=' || COALESCE(m.external_message_id, '-'), ', ')
          FROM chat_messages m JOIN chat_threads t2 ON t2.thread_id = m.thread_id
         WHERE t2.shipment_id = t.shipment_id AND m.is_duplicate = 1) AS flagged_duplicate_msgs
FROM chat_threads t
WHERE t.shipment_id IS NOT NULL
GROUP BY t.driver_id, t.shipment_id, t.thread_intent
HAVING COUNT(*) > 1
```

**Actual result: 1 row(s)**

| driver_id | shipment_id | thread_intent | threads | flagged_duplicate_msgs |
|---|---|---|---|---|
| DRV006 | SHP1006 | REPORT_DELAY | THR001, THR009 | MSG015 ext=wa-9009 |

### A16 — Operational email QUEUED or FAILED

```sql
SELECT o.operational_message_id, o.shipment_id, o.appointment_id, o.channel,
       o.recipient_address, o.delivery_status, a.appointment_status
FROM operational_messages o
LEFT JOIN appointments a ON a.appointment_id = o.appointment_id
WHERE o.delivery_status IN ('QUEUED','FAILED')
```

**Actual result: 2 row(s)**

| operational_message_id | shipment_id | appointment_id | channel | recipient_address | delivery_status | appointment_status |
|---|---|---|---|---|---|---|
| OM002 | SHP1013 | APT1013A | EMAIL | neha.bansal@setuhaul.example | QUEUED | PENDING_CONFIRMATION |
| OM004 | SHP1015 | APT1015A | EMAIL | night.shift@setuhaul.example | FAILED | CONFIRMED |

### A17 — Facility contact with no email

```sql
SELECT contact_id, facility_id, contact_role, contact_name, phone
FROM facility_contacts
WHERE email IS NULL OR TRIM(email) = ''
```

**Actual result: 1 row(s)**

| contact_id | facility_id | contact_role | contact_name | phone |
|---|---|---|---|---|
| CON005 | FAC-GGN-01 | NIGHT_SHIFT_COORDINATOR | Vacant Position | +91-124-5001209 |

### A18 — NO_SHOW appointment while the shipment is still ASSIGNED / live

```sql
SELECT a.appointment_id, a.shipment_id, a.appointment_status, a.is_current,
       s.current_status,
       (SELECT COUNT(*) FROM appointments x
         WHERE x.shipment_id = s.shipment_id AND x.is_current = 1
           AND x.appointment_status IN ('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS')) AS active_appointments_now
FROM appointments a
JOIN shipments s ON s.shipment_id = a.shipment_id
WHERE a.appointment_status = 'NO_SHOW' AND s.current_status IN ('ASSIGNED','IN_TRANSIT','WAITING','IN_DOCK')
```

**Actual result: 1 row(s)**

| appointment_id | shipment_id | appointment_status | is_current | current_status | active_appointments_now |
|---|---|---|---|---|---|
| APT1018 | SHP1018 | NO_SHOW | 0 | ASSIGNED | 0 |

### A19 — Cancelled shipment that still has an active appointment or a chat

```sql
SELECT * FROM (
  SELECT s.shipment_id, s.current_status,
         (SELECT GROUP_CONCAT(a.appointment_id || ':' || a.appointment_status, ', ')
            FROM appointments a WHERE a.shipment_id = s.shipment_id
             AND a.appointment_status IN ('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS')) AS active_appointments,
         (SELECT GROUP_CONCAT(t.thread_id, ', ') FROM chat_threads t
           WHERE t.shipment_id = s.shipment_id) AS threads
  FROM shipments s
  WHERE s.current_status = 'CANCELLED')
WHERE active_appointments IS NOT NULL OR threads IS NOT NULL
```

**Actual result: 1 row(s)**

| shipment_id | current_status | active_appointments | threads |
|---|---|---|---|
| SHP1019 | CANCELLED | NULL | THR012 |

### A20 — Dock marked ACTIVE while a breakdown is in progress at the snapshot

```sql
SELECT d.dock_id, d.dock_code, d.dock_status, e.dock_event_id, e.event_type,
       e.event_start_ts, e.event_end_ts
FROM docks d
JOIN dock_status_events e ON e.dock_id = d.dock_id
WHERE d.dock_status = 'ACTIVE' AND e.event_type IN ('BREAKDOWN','MAINTENANCE')
  AND julianday(e.event_start_ts) <= julianday('2026-08-04T09:40:00+05:30')
  AND julianday(COALESCE(e.event_end_ts, '9999-12-31')) > julianday('2026-08-04T09:40:00+05:30')
```

**Actual result: 1 row(s)**

| dock_id | dock_code | dock_status | dock_event_id | event_type | event_start_ts | event_end_ts |
|---|---|---|---|---|---|---|
| DOCK-JAI-D3 | D3 | ACTIVE | DEVT001 | BREAKDOWN | 2026-08-04T09:15:00+05:30 | 2026-08-04T13:00:00+05:30 |

### A21 — Appointment status change timestamped after the snapshot clock (09:40)

```sql
SELECT a.appointment_id, a.shipment_id, a.slot_id, sl.slot_start_ts, a.appointment_status,
       a.cancelled_at, a.updated_at
FROM appointments a
JOIN appointment_slots sl ON sl.slot_id = a.slot_id
WHERE julianday(a.updated_at) > julianday('2026-08-04T09:40:00+05:30')
ORDER BY a.updated_at
```

**Actual result: 6 row(s)**

| appointment_id | shipment_id | slot_id | slot_start_ts | appointment_status | cancelled_at | updated_at |
|---|---|---|---|---|---|---|
| APT1016A | SHP1016 | SLOT-JAI-072 | 2026-08-04T09:30:00+05:30 | CANCELLED | 2026-08-04T09:50:00+05:30 | 2026-08-04T09:50:00+05:30 |
| APT1014A | SHP1014 | SLOT-JAI-004 | 2026-08-04T11:00:00+05:30 | PENDING_CONFIRMATION | NULL | 2026-08-04T09:52:00+05:30 |
| APT1017 | SHP1017 | SLOT-JAI-005 | 2026-08-04T12:00:00+05:30 | CONFIRMED | NULL | 2026-08-04T10:00:00+05:30 |
| APT1019 | SHP1019 | SLOT-JAI-051 | 2026-08-04T16:00:00+05:30 | CANCELLED | 2026-08-04T10:10:00+05:30 | 2026-08-04T10:10:00+05:30 |
| APT1018 | SHP1018 | SLOT-JAI-019 | 2026-08-04T12:00:00+05:30 | NO_SHOW | NULL | 2026-08-04T12:35:00+05:30 |
| APT1015A | SHP1015 | SLOT-JAI-066 | 2026-08-04T17:00:00+05:30 | CONFIRMED | NULL | 2026-08-04T16:30:00+05:30 |

