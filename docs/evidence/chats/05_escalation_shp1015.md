# 05_escalation_shp1015

- Scenario: `reefer_no_slot` · business clock `2026-08-04 16:30:00+05:30` · model `openai/gpt-4.1-mini`
- Driver: `DRV015` · thread `THR005`
- Produced by `scripts/live_chats.py` (real LLM, real tools, temp DB). Raw: same name `.json`.

## Turn 1

**Driver:** Evening traffic. ETA 6:30. Can the reefer unload tonight?

- 🔧 **call** `my_shipment_status({})`
- ↩️ **result** `my_shipment_status`: `{"shipment_id": "SHP1015", "priority": "HIGH", "status": "IN_TRANSIT", "eta": "2026-08-04T18:30:00+05:30", "current_slot": {"slot_id": "SLOT-JAI-066", "dock": "D5", "start": "2026-08-04T17:00:00+05:30", "end": "2026-08-04T18:00:00+05:30"}}`
- 🔧 **call** `record_eta({"arrival_time": "18:30", "shipment_id": "SHP1015"})`
- ↩️ **result** `record_eta`: `{"shipment_id": "SHP1015", "eta": "2026-08-04T18:30:00+05:30", "confidence": "HIGH", "needs_confirmation": false, "message": "Recorded. If the driver wants a new slot, call slot_options."}`
- 🔧 **call** `slot_options({"shipment_id": "SHP1015"})`
- ↩️ **result** `slot_options`: `{"shipment_id": "SHP1015", "options": [], "escalated": true, "message": "No valid slot is open. Support has this delivery. Do not offer or request slots for it. Tell the driver our support team has been told and will contact them. You can still answer questions about the shipment."}`

**Agent (shown to driver):** There are no open slots for unloading tonight. Our support team has been informed and will contact you soon about this delivery. Let me know if you have any other questions.

## Turn 2

**Driver:** Please request any reefer slot tonight, even late.


**Agent (shown to driver):** There are no available slots tonight for your delivery. Our support team has been informed and will contact you soon.

## ETA rows written (1)

| eta_update_id | shipment_id | source_type | declared_eta_ts | confidence_code | note | created_at |
|---|---|---|---|---|---|---|
| ETA-683467F491 | SHP1015 | DRIVER_DECLARED | 2026-08-04T18:30:00+05:30 | HIGH | Via driver chat. Driver said: "Evening traffic. ETA 6:30. Can the reefer unload tonight?" | 2026-08-04T16:30:00+05:30 |

## Slot requests (0)

## Escalations (1)

| escalation_id | driver_id | thread_id | shipment_id | level | category | severity | summary | dedupe_key | status | created_at | resolved_at | resolved_by | resolution_note |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | DRV015 | THR005 | SHP1015 | HANDOFF | NO_VALID_SLOT | HIGH | Mohammed Salim (DRV015), shipment SHP1015 (HIGH). No valid dock slot is open for this load (no feasible slot after ETA 18:30). Needs a manual slot. | NO_VALID_SLOT:shipment:SHP1015 | OPEN | 2026-11-29T09:42:31.215181+00:00 | None | None | None |

## Support API (`GET /support/escalations?status=OPEN`)

```json
{
  "status_code": 200,
  "body": {
    "escalations": [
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
    ]
  }
}
```
