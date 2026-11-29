# SetuHaul Dock Assistant — Readout for Management

## What it does
A driver who is running late chats with the assistant from their phone. The assistant finds their
delivery, checks which dock times they can still reach, and puts their chosen time in for a
decision. The decision is made by fixed business rules, not by the chat assistant. Within seconds
the driver is told either "booked" or "not booked", with the reason and the next time that works.
If nothing works, a person on the support team takes over.

## Booking policy, in plain words
- **Seeing a time is not reserving it.** The times shown to a driver are open at that moment.
  Other drivers can see and ask for the same time.
- **A driver saying "yes" is not a booking.** It is a request. Requests for the same time are
  collected for about ten seconds and decided together, so a more urgent truck that asks a few
  seconds later is not beaten just for being slower to type.
- **The driver's new arrival time is recorded.** An exact time ("reaching 11:20") is taken as
  firm. A vague one ("late by one hour", "around 1 pm") is saved as an estimate, and the driver
  is asked to confirm the exact time before any slot is requested.
- **Who gets priority:** first a truck already at the gate, then the more urgent load (critical,
  then high, normal, low), then the truck that had the earlier original booking, then whoever
  asked first. Every driver who misses out is told which of these decided it.
- **Dock rules are never bent:** cold-chain loads only go to the refrigerated dock. Heavy loads
  only go to a dock rated for their weight. No time is offered before the truck can arrive.
- **Long unloads:** today a load that needs longer than a slot is not offered that slot. If no
  slot is long enough, the case goes to a person. There is no approval step yet.
- **Warehouse confirmation and hold times:** *not in place yet.* Today a decided booking counts
  as confirmed straight away, and nothing holds a slot for a driver while they decide.
- **One slot, one truck:** we tested many drivers taking the same time at the same instant, over
  hundreds of attempts. Exactly one booking was made every time.

## When a person takes over
| Situation | What happens |
|---|---|
| Accident, injury, breakdown, anything unsafe | Support is alerted at once (top urgency). The driver is told to call 112 if anyone is hurt. |
| No suitable dock time is left | Support is asked to arrange one manually. The assistant stops offering times for that load. |
| Suspicious messages, or the assistant failing twice in a row | Flagged for support to review. The chat carries on. |

## What it does not do today
It does not ask the warehouse to confirm, hold slots, apply the 9 pm cut-off, re-plan the whole
facility, or send email/SMS. A booking already made is not released automatically when the
truck's new arrival time means it will miss it. Duplicate messages are caught only when the
messaging system resends the exact same message.

## Risks: data problems to fix at the source
| Problem found in the data | Business impact |
|---|---|
| Arrival-time updates and booking changes dated *after* the snapshot (e.g. a no-show recorded at 12:35 in a 9:40 snapshot) | Decisions can rest on information nobody had yet; a slot can look free before the truck has actually failed to show |
| Two trucks booked on docks too light for them (21 t and 20.5 t on 20 t docks); four booked into slots shorter than their unload | Trucks turned away or late, and the trucks after them delayed |
| Six current bookings the truck can no longer reach | Capacity is held for trucks that will miss it |
| A dock under breakdown still listed as active, with one slot left open during the breakdown | Drivers may be sent to a broken dock |
| Vague arrival times ("late by one hour") stored next to firm ones | Slots spent on guesses |
| Same delay reported twice through WhatsApp; two warehouse emails queued or failed; night-shift contact with no email | Double handling, and confirmations people think were sent but were not |

## Recommended next steps
1. **Add the warehouse step:** a decided slot becomes "awaiting warehouse" with a time limit
   before it counts as confirmed.
2. **Act on the new arrival time:** release bookings the truck can no longer reach, and let
   estimated times count for less when trucks compete for a slot.
3. **Clean the data at source:** stamp every record with when it was known, flag dock breakdowns
   against open slots, and check weight and unload time against existing bookings each day.
