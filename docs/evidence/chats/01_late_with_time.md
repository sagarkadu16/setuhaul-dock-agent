# 01_late_with_time

- Scenario: `two_drivers_one_slot` · business clock `2026-08-04 09:40:00+05:30` · model `openai/gpt-4.1-mini`
- Driver: `DRV006` · thread `THR-782113e406af`
- Produced by `scripts/live_chats.py` (real LLM, real tools, temp DB). Raw: same name `.json`.

## Turn 1

**Driver:** Stuck in traffic after Shahpura, reaching Jaipur at 11:20. Any slot after 12?

- 🔧 **call** `my_shipment_status({})`
- ↩️ **result** `my_shipment_status`: `{"shipment_id": "SHP1006", "priority": "HIGH", "status": "IN_TRANSIT", "eta": "2026-08-04T11:20:00+05:30", "current_slot": {"slot_id": "SLOT-JAI-045", "dock": "D4", "start": "2026-08-04T10:00:00+05:30", "end": "2026-08-04T11:00:00+05:30"}}`
- 🔧 **call** `record_eta({"arrival_time": "11:20", "shipment_id": "SHP1006"})`
- ↩️ **result** `record_eta`: `{"shipment_id": "SHP1006", "eta": "2026-08-04T11:20:00+05:30", "confidence": "HIGH", "needs_confirmation": false, "message": "Recorded. If the driver wants a new slot, call slot_options."}`
- 🔧 **call** `slot_options({"shipment_id": "SHP1006"})`
- ↩️ **result** `slot_options`: `{"shipment_id": "SHP1006", "options": [{"slot_id": "SLOT-JAI-019", "dock": "D2", "start": "2026-08-04T12:00:00+05:30", "end": "2026-08-04T13:00:00+05:30"}, {"slot_id": "SLOT-JAI-006", "dock": "D1", "start": "2026-08-04T13:00:00+05:30", "end": "2026-08-04T14:00:00+05:30"}, {"slot_id": "SLOT-JAI-020", "dock": "D2", "start": "2026-08-04T13:00:00+05:30", "end": "2026-08-04T14:00:00+05:30"}]}`

**Agent (shown to driver):** I found slots after 12:00 for you:
- Dock D2 from 12:00 to 13:00
- Dock D1 from 13:00 to 14:00
- Dock D2 from 13:00 to 14:00

Which one do you prefer?

Slot buttons: SLOT-JAI-019, SLOT-JAI-006, SLOT-JAI-020

## ETA rows written (1)

| eta_update_id | shipment_id | source_type | declared_eta_ts | confidence_code | note | created_at |
|---|---|---|---|---|---|---|
| ETA-775FD273C7 | SHP1006 | DRIVER_DECLARED | 2026-08-04T11:20:00+05:30 | HIGH | Via driver chat. Driver said: "Stuck in traffic after Shahpura, reaching Jaipur at 11:20. Any slot after 12?" | 2026-08-04T09:40:00+05:30 |

## Slot requests (0)

## Escalations (0)
