# SetuHaul Dock Agent

**A chat assistant that rebooks dock slots for late trucks, where the LLM talks and Python decides.**

Built for the SetuHaul Logistics FDE challenge ([brief](docs/brief/SetuHaul_Logistics_FDE_Challenge_Project_Brief.pdf)).
The app lives in [`src/setuhaul/`](src/setuhaul/).

▶️ **Demo video:** [watch on Google Drive](https://drive.google.com/file/d/1NNCSrndRKPwf42T-wZihN1n1_vz6IBB_/view?usp=sharing)

---

## 1. Submission index

| # | Deliverable | Link |
|---|---|---|
| 1 | Problem definition + data audit | [docs/01_problem_definition_and_data_audit.md](docs/01_problem_definition_and_data_audit.md) |
| 2 | Decision register (13 decisions) | [docs/02_decision_register.md](docs/02_decision_register.md) |
| 3 | Working prototype | This README ([How it works](#3-how-it-works), [Quick start](#4-quick-start), [Demo](#6-demo-walkthrough)) |
| 4 | Scenario run ending in escalation | [docs/04_scenario_escalation.md](docs/04_scenario_escalation.md) |
| 5 | Integrity proof (no double-booking) | [docs/05_integrity_proof.md](docs/05_integrity_proof.md) |
| 6 | Client readout (one page) | [docs/06_client_readout.md](docs/06_client_readout.md) |
| + | Demo video | [Google Drive](https://drive.google.com/file/d/1NNCSrndRKPwf42T-wZihN1n1_vz6IBB_/view?usp=sharing) |
| + | Evidence (raw outputs of every run) | [docs/evidence/](docs/evidence/) |
| + | Known gaps | [docs/gaps.md](docs/gaps.md) |

## 2. Results at a glance

Every number comes from a recorded run in [docs/evidence/](docs/evidence/).

| Check | Result | Evidence |
|---|---|---|
| Data audit | 21 checks on the seed DB, each with its SQL | [audit_output.txt](docs/evidence/audit_output.txt) · [audit.py](src/setuhaul/audit.py) |
| Tests | 259 passed | [pytest_output.txt](docs/evidence/pytest_output.txt) · [tests/](tests/) |
| Race test | 50/50 rounds × 3 modes, 7 contenders, 0 double-bookings | [race_repeat_output.txt](docs/evidence/race_repeat_output.txt) · [race_repeat.py](scripts/race_repeat.py) |
| Evals | 9/9 on the real model (`openai/gpt-4.1-mini` via OpenRouter) | [evals_local_output.txt](docs/evidence/evals_local_output.txt) · [cases.py](src/setuhaul/evals/cases.py) |
| Escalation | Live run: SHP1015 has no valid slot → `HANDOFF` ticket (`NO_VALID_SLOT`) for support | [04_scenario_escalation.md](docs/04_scenario_escalation.md) · [chat 05](docs/evidence/chats/05_escalation_shp1015.md) |

## 3. How it works

```mermaid
flowchart LR
    D["Driver"] --> UI["Driver UI<br/>ui/app.py (Streamlit)"]
    S["Support team"] --> SUI["Support UI<br/>ui/support.py (Streamlit)"]
    UI -->|"/login /chat /notifications"| API["FastAPI<br/>api/main.py"]
    SUI -->|"/support/*"| API
    API --> AG["LangGraph agent<br/>agent/"]
    AG <-->|"messages, tool calls"| LLM(["LLM<br/>OpenRouter"])
    AG --> T["Driver tools<br/>tools/driver_tools.py"]
    API --> SV
    T --> SV["Services<br/>slots · contention · booking · escalation"]
    SV --> DB[("SQLite<br/>data/app.db")]
```

Core rules:

- **Identity comes from the session, not the LLM.** Tools get the driver ID from the login token; the model can't name another driver. ([api/deps.py](src/setuhaul/api/deps.py), [tools/context.py](src/setuhaul/tools/context.py))
- **Slots come only from Python.** Feasibility (dock type, weight, unload time, arrival) is checked in code; the model only relays results. ([services/slots.py](src/setuhaul/services/slots.py))
- **Contested slots wait 10 s, then rank.** Order: already on site → priority → earlier booked appointment → arrival order. ([services/priority.py](src/setuhaul/services/priority.py), [services/contention.py](src/setuhaul/services/contention.py))
- **Race-safe booking.** `BEGIN IMMEDIATE` re-checks the slot inside the transaction; a partial unique index on active appointments is the backstop. ([services/booking.py](src/setuhaul/services/booking.py), [db/connection.py](src/setuhaul/db/connection.py), [index DDL](data/seed/setuhaul_schema_and_seed.sql#L548))
- **Output guardrail.** A reply that says "booked" is replaced if the database has no won request for that driver. ([services/guardrails.py](src/setuhaul/services/guardrails.py))

Booking states: **shown** (`slot_options`) → **requested** (`PENDING`, 10 s window) → **`WON`** (appointment written) or **`LOST` / `FAILED`** (next valid slot offered) → **escalated** (`HANDOFF`) when no valid slot is left.

## 4. Quick start

Prerequisites: Python 3.13 ([.python-version](.python-version)) and [uv](https://docs.astral.sh/uv/) (tested with 0.13.9).

```bash
git clone <this repo> && cd setuhaul-dock-agent
uv sync
cp .env.example .env          # then fill in the 3 required values below

# Load a scenario into data/app.db (the seed DB is never modified)
uv run python scripts/load_scenario.py two_drivers_one_slot

# Run, each in its own terminal
uv run --env-file .env uvicorn setuhaul.api.main:app --reload # API      http://localhost:8000
uv run streamlit run ui/app.py                                # Driver   http://localhost:8501
uv run streamlit run ui/support.py --server.port 8502         # Support  http://localhost:8502
```

`--env-file .env` exports the `LANGSMITH_*` values to the API process. `config.py` reads
`.env` only into `Settings` and does not export it, so without the flag nothing is traced.

Required `.env` values ([.env.example](.env.example), validated in [config.py](src/setuhaul/config.py)):

| Variable | What to put | Why |
|---|---|---|
| `LLM_API_KEY` | An [OpenRouter](https://openrouter.ai/keys) key | The agent's LLM. Not needed for tests, audit, race or traces |
| `APP_CLOCK` | `2026-08-04T09:40:00+05:30` | The business "now". Must match the scenario you load (the loader checks) |
| `SESSION_SECRET` | 32+ random characters: `python3 -c "import secrets; print(secrets.token_urlsafe(32))"` | Signs login tokens. The app refuses to start if shorter |

Keep the defaults for the rest: `AUTH_MODE=local`, `SUPPORT_EMAILS=ops@setuhaul.test`, `LLM_MODEL=openai/gpt-4.1-mini`.

Scenarios ([scenarios/](scenarios/)):

| Scenario | `APP_CLOCK` | Shows |
|---|---|---|
| `two_drivers_one_slot` | `2026-08-04T09:40:00+05:30` | Two late drivers want D2 12:00; priority decides |
| `reefer_no_slot` | `2026-08-04T16:30:00+05:30` | Reefer truck SHP1015 with no valid dock → escalation |

> Set `APP_CLOCK` back to 09:40 after the escalation demo. Tests and `trace_cases.py` load
> `two_drivers_one_slot` and fail if the clocks don't match.

Demo logins (`AUTH_MODE=local`, email only; `.test` addresses can't receive mail):

| Email | Who | Phone (from seed) | Scenario |
|---|---|---|---|
| `manoj@setuhaul.test` | DRV006 Manoj Sharma, SHP1006 (HIGH) | +91-9000010006 | two_drivers_one_slot |
| `arjun@setuhaul.test` | DRV012 Arjun Das, SHP1012 (NORMAL) | +91-9000010012 | two_drivers_one_slot |
| `salim@setuhaul.test` | DRV015 Mohammed Salim, SHP1015 (reefer) | +91-9000010015 | reefer_no_slot |
| `ops@setuhaul.test` | Support team | — | Support UI, any scenario |

## 5. Reproduce the evidence

Tests, audit, race and traces need no network and no API key (but do need `.env` with `APP_CLOCK` at 09:40).

| What | Command | Output file |
|---|---|---|
| Tests | `uv run pytest -q` | [pytest_output.txt](docs/evidence/pytest_output.txt) |
| Data audit (read-only, 21 checks) | `uv run python -m setuhaul.audit` | [audit_output.txt](docs/evidence/audit_output.txt) |
| Race: 50 rounds × 3 modes | `uv run python scripts/race_repeat.py 50` | [race_repeat_output.txt](docs/evidence/race_repeat_output.txt) |
| Decision-register traces (no LLM) | `uv run python scripts/trace_cases.py` | [trace_cases.txt](docs/evidence/trace_cases.txt) |
| Live chats (real model) | `uv run --env-file .env python scripts/live_chats.py` | [chats/](docs/evidence/chats/) |
| Evals, printed locally (real model) | `uv run --env-file .env python scripts/run_evals.py --local` | [evals_local_output.txt](docs/evidence/evals_local_output.txt) |
| Evals as a LangSmith experiment | `uv run --env-file .env python scripts/run_evals.py` | LangSmith (needs `LANGSMITH_*` in `.env`); see [observability-evals.md](docs/observability-evals.md) |

## 6. Demo walkthrough

**Two drivers, one slot** (`two_drivers_one_slot`, clock 09:40):

1. Load the scenario and start the API and driver UI (see [Quick start](#4-quick-start)).
2. Open http://localhost:8501 in two browser tabs. Log in as `manoj@setuhaul.test` in one and `arjun@setuhaul.test` in the other.
3. Manoj: *"Stuck in traffic, reaching 11:20."* Arjun: *"Running late, reaching 11:10."* Each sees slot buttons; D2 12:00–13:00 is first.
4. Within 10 seconds of each other, both tap **D2 12:00**. Each is told the request is pending.
5. About 10 s later a 🔔 notification arrives. Manoj: *"✅ Confirmed: dock D2, 12:00–13:00 is booked for shipment SHP1006."* Arjun: *"❌ Not booked … another truck was ranked ahead on: priority. Next valid slot: dock D1, 13:00–14:00."* (expected outcome in [the scenario file](scenarios/two_drivers_one_slot.yaml); recorded run in [trace_cases.txt](docs/evidence/trace_cases.txt))

**Escalation** (`reefer_no_slot`):

6. Set `APP_CLOCK=2026-08-04T16:30:00+05:30`, load `reefer_no_slot`, restart the API. Log in as `salim@setuhaul.test` and say *"Evening traffic. ETA 6:30. Can the reefer unload tonight?"* The agent says no slot fits and support has been told. Open http://localhost:8502, log in as `ops@setuhaul.test`: the HANDOFF card for SHP1015 is there, with **Mark resolved**. Full run: [04_scenario_escalation.md](docs/04_scenario_escalation.md).

## 7. Project structure

```text
src/setuhaul/
  agent/       LangGraph graph, prompts, LLM client, conversation memory
  tools/       Tools the LLM may call; driver identity injected from the session
  services/    Business rules: slots, priority, contention, booking, escalation, guardrails, auth
  db/          SQLite connection (BEGIN IMMEDIATE), queries, writes, scenario loader, app schema
  api/         FastAPI routes, auth dependencies, request/response schemas
  models/      Pydantic domain models
  evals/       Eval cases, evaluators, harness
  audit.py     The 21 data-audit checks
ui/            Streamlit driver chat (app.py) and support page (support.py)
scenarios/     YAML scenarios loaded into data/app.db
scripts/       Scenario loader and evidence scripts (race, traces, live chats, evals)
tests/         pytest suite (fake LLM, no network)
infra/         AWS CDK (Python): Cognito auth stack, EC2 + CloudFront hosting stack
deploy/        Docker Compose and release scripts for the server
data/seed/     Client seed DB and schema (read-only)
docs/          Submission documents, evidence, gaps, Level 2 log
app/           Earlier read-only driver-chat MVP, kept so its tests still run
```

## 8. Library versions

Recorded on 2026-11-29 in [docs/evidence/versions.md](docs/evidence/versions.md) (full list: [pip_freeze.txt](docs/evidence/pip_freeze.txt)). All versions are pinned in [uv.lock](uv.lock).

| Component | Version |
|---|---|
| Python | 3.13.18 |
| SQLite (linked by `sqlite3`) | 3.53.1 |
| langgraph | 1.2.24 |
| langchain-core | 1.8.4 |
| langchain-openai | 1.8.5 |
| langsmith | 0.16.2 |
| openai | 3.58.0 |
| fastapi | 0.165.0 |
| uvicorn | 0.54.0 |
| pydantic | 2.14.4 |
| pydantic-settings | 2.16.3 |
| streamlit | 1.67.0 |
| pytest | 9.2.0 |
| boto3 | 1.44.13 |
| pyjwt | 2.15.1 |
| aws-cdk-lib | 2.278.0 |

## 9. Deployment (Level 2)

Drivers log in with Amazon Cognito passwordless email OTP (`AUTH_MODE=cognito`). The app runs as
Docker Compose on one EC2 t4g.small behind CloudFront HTTPS, with secrets in AWS Secrets Manager;
everything is defined in CDK ([infra/](infra/)). Decisions, steps and change log: [docs/level-2.md](docs/level-2.md).

## 10. Known limits

Top five from [docs/gaps.md](docs/gaps.md):

| Gap | One line |
|---|---|
| G1 | No warehouse confirmation step: a won slot is written `CONFIRMED` directly |
| G2 | No holds: nothing reserves a slot while a driver decides, apart from the 10 s contest window |
| G7 | RULE005 (no new start after 21:00 without approval) is not applied |
| G6 | Duplicate detection is per thread; the same text sent in a new thread is not caught |
| G8 | Dock breakdown/maintenance events are not part of the slot feasibility check |

## 11. Author

Sagar Kadu, FDE Academy (IIT Roorkee × Futurense) challenge.

- LinkedIn: `<add link>`
- Portfolio: `<add link>`
