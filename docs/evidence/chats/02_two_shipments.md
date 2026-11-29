# 02_two_shipments

- Scenario: `two_drivers_one_slot` · business clock `2026-08-04 09:40:00+05:30` · model `openai/gpt-4.1-mini`
- Driver: `DRV007` · thread `THR-a39b79b26de0`
- Produced by `scripts/live_chats.py` (real LLM, real tools, temp DB). Raw: same name `.json`.

## Turn 1

**Driver:** I'm running late, can you check my dock slot?

- 🔧 **call** `my_shipment_status({})`
- ↩️ **result** `my_shipment_status`: `{"needs_choice": true, "message": "Ask the driver which shipment this is about.", "options": ["SHP1007", "SHP1016"]}`

**Agent (shown to driver):** You have two shipments: SHP1007 and SHP1016. Which one do you want me to check the dock slot for?

## Turn 2

**Driver:** SHP1016. I will reach at 12:00.

- 🔧 **call** `record_eta({"arrival_time": "12:00", "shipment_id": "SHP1016"})`
- ↩️ **result** `record_eta`: `{"shipment_id": "SHP1016", "eta": "2026-08-04T12:00:00+05:30", "confidence": "HIGH", "needs_confirmation": false, "message": "Recorded. If the driver wants a new slot, call slot_options."}`
- 🔧 **call** `slot_options({"shipment_id": "SHP1016"})`
- ↩️ **result** `slot_options`: `{"shipment_id": "SHP1016", "options": [{"slot_id": "SLOT-JAI-074", "dock": "D6", "start": "2026-08-04T12:30:00+05:30", "end": "2026-08-04T14:00:00+05:30"}, {"slot_id": "SLOT-JAI-075", "dock": "D6", "start": "2026-08-04T14:00:00+05:30", "end": "2026-08-04T15:30:00+05:30"}, {"slot_id": "SLOT-JAI-076", "dock": "D6", "start": "2026-08-04T15:30:00+05:30", "end": "2026-08-04T17:00:00+05:30"}]}`

**Agent (shown to driver):** For shipment SHP1016, you can choose these dock slots at dock D6: 12:30 to 14:00, 14:00 to 15:30, or 15:30 to 17:00. Which one do you want?

Slot buttons: SLOT-JAI-074, SLOT-JAI-075, SLOT-JAI-076

## ETA rows written (1)

| eta_update_id | shipment_id | source_type | declared_eta_ts | confidence_code | note | created_at |
|---|---|---|---|---|---|---|
| ETA-F27A4AFCC2 | SHP1016 | DRIVER_DECLARED | 2026-08-04T12:00:00+05:30 | HIGH | Via driver chat. Driver said: "SHP1016. I will reach at 12:00." | 2026-08-04T09:40:00+05:30 |

## Slot requests (0)

## Escalations (0)
