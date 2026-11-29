-- Tables owned by the app (the seed schema is owned by the client and left as-is).

-- Login identity: one email per driver. Linked by driver_id, resolved from phone at load time.
CREATE TABLE IF NOT EXISTS app_users (
    email       TEXT PRIMARY KEY COLLATE NOCASE,
    driver_id   TEXT NOT NULL UNIQUE REFERENCES drivers(driver_id),
    cognito_sub TEXT UNIQUE,
    created_at  TEXT NOT NULL
);


-- A driver's request for a contested slot. Waits until decide_after, then is ranked.
-- Times here are SYSTEM time in UTC (real elapsed time), not scenario time.
CREATE TABLE IF NOT EXISTS slot_requests (
    request_seq      INTEGER PRIMARY KEY AUTOINCREMENT,
    slot_id          TEXT NOT NULL REFERENCES appointment_slots(slot_id),
    shipment_id      TEXT NOT NULL REFERENCES shipments(shipment_id),
    driver_id        TEXT NOT NULL REFERENCES drivers(driver_id),
    requested_at     TEXT NOT NULL,
    decide_after     TEXT NOT NULL,
    status           TEXT NOT NULL DEFAULT 'PENDING'
                     CHECK (status IN ('PENDING', 'WON', 'LOST', 'FAILED')),
    appointment_id   TEXT REFERENCES appointments(appointment_id),
    offered_slot_id  TEXT REFERENCES appointment_slots(slot_id),
    decision_note    TEXT,
    decided_at       TEXT
);

-- One open request per shipment: a driver can't queue for two slots at once.
CREATE UNIQUE INDEX IF NOT EXISTS ux_pending_request_per_shipment
    ON slot_requests(shipment_id) WHERE status = 'PENDING';

-- Fast lookup of "pending requests for this slot".
CREATE INDEX IF NOT EXISTS ix_slot_requests_slot_status
    ON slot_requests(slot_id, status);

CREATE UNIQUE INDEX IF NOT EXISTS ux_chat_message_external_id
    ON chat_messages(thread_id, external_message_id)
    WHERE external_message_id IS NOT NULL;

-- Outbox: one message per decided slot request, written in the SAME transaction
-- as the decision. Delivery channels (UI polling now, SMS later) read from here.
-- AUTOINCREMENT: ids are never reused, so "after id N" is a safe polling cursor.
CREATE TABLE IF NOT EXISTS notifications (
    notification_id INTEGER PRIMARY KEY AUTOINCREMENT,
    driver_id       TEXT NOT NULL REFERENCES drivers(driver_id),
    request_seq     INTEGER NOT NULL UNIQUE REFERENCES slot_requests(request_seq),
    kind            TEXT NOT NULL CHECK (kind IN ('SLOT_CONFIRMED', 'SLOT_NOT_BOOKED')),
    message_text    TEXT NOT NULL,
    created_at      TEXT NOT NULL
);

-- "New notifications for this driver after id N", which is what the poller asks.
CREATE INDEX IF NOT EXISTS ix_notifications_driver
    ON notifications(driver_id, notification_id);

-- Issues handed to the support team. Also the support page's inbox.
-- HANDOFF: a human must act, and slot requests for that shipment are refused until resolved.
-- REVIEW: a human should look, and the agent carries on as normal.
-- summary is built by Python from DB facts and the driver's own words, never by the LLM.
-- Times are SYSTEM time in UTC (real events), not scenario time.
CREATE TABLE IF NOT EXISTS escalations (
    escalation_id    INTEGER PRIMARY KEY AUTOINCREMENT,
    driver_id        TEXT NOT NULL REFERENCES drivers(driver_id),
    thread_id        TEXT REFERENCES chat_threads(thread_id),
    shipment_id      TEXT REFERENCES shipments(shipment_id),
    level            TEXT NOT NULL CHECK (level IN ('HANDOFF', 'REVIEW')),
    category         TEXT NOT NULL
                     CHECK (category IN ('EMERGENCY', 'NO_VALID_SLOT', 'PROMPT_INJECTION', 'AGENT_FAILURE')),
    severity         TEXT NOT NULL CHECK (severity IN ('LOW', 'MEDIUM', 'HIGH', 'CRITICAL')),
    summary          TEXT NOT NULL,
    dedupe_key       TEXT NOT NULL,
    status           TEXT NOT NULL DEFAULT 'OPEN' CHECK (status IN ('OPEN', 'RESOLVED')),
    created_at       TEXT NOT NULL,
    resolved_at      TEXT,
    resolved_by      TEXT,
    resolution_note  TEXT
);

-- One OPEN escalation per issue: the same trigger firing twice adds no second ticket.
CREATE UNIQUE INDEX IF NOT EXISTS ux_open_escalation_dedupe
    ON escalations(dedupe_key) WHERE status = 'OPEN';

-- The booking guard asks "any open hand-off for this driver" on every slot request.
CREATE INDEX IF NOT EXISTS ix_escalations_driver_open
    ON escalations(driver_id, status, level);
