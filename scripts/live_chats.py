"""Run real conversations through the agent (real LLM from .env) and save full transcripts.

Usage: uv run --env-file .env python scripts/live_chats.py [chat_id ...]
Writes docs/evidence/chats/<chat_id>.md and .json: every driver message, every tool call
with its arguments and result, every reply, plus the DB rows the chat created.

Same path as the evals (setuhaul.evals.harness): fresh temp databases per chat, the real
run_turn(). Costs a few cents. LangSmith tracing is switched off for these runs.
"""

import os

os.environ["LANGSMITH_TRACING"] = "false"
os.environ["LANGCHAIN_TRACING_V2"] = "false"

import json  # noqa: E402
import sys  # noqa: E402
import tempfile  # noqa: E402
from pathlib import Path  # noqa: E402
from typing import Any  # noqa: E402

from fastapi.testclient import TestClient  # noqa: E402
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage  # noqa: E402

from setuhaul.agent.memory import get_checkpointer  # noqa: E402
from setuhaul.agent.runner import run_turn  # noqa: E402
from setuhaul.clock import SystemClock, get_clock  # noqa: E402
from setuhaul.config import get_settings  # noqa: E402
from setuhaul.db.connection import open_db  # noqa: E402
from setuhaul.db.scenario import load_scenario  # noqa: E402
from setuhaul.services import chat  # noqa: E402

OUT = Path(__file__).resolve().parents[1] / "docs" / "evidence" / "chats"
SUPPORT_EMAIL = "ops@setuhaul.test"
CLOCK_0940 = "2026-08-04T09:40:00+05:30"
CLOCK_1630 = "2026-08-04T16:30:00+05:30"

CHATS: list[dict[str, Any]] = [
    {"id": "01_late_with_time", "scenario": "two_drivers_one_slot", "clock": CLOCK_0940,
     "driver_id": "DRV006", "thread": None,
     "turns": ["Stuck in traffic after Shahpura, reaching Jaipur at 11:20. Any slot after 12?"]},
    {"id": "02_two_shipments", "scenario": "two_drivers_one_slot", "clock": CLOCK_0940,
     "driver_id": "DRV007", "thread": None,
     "turns": ["I'm running late, can you check my dock slot?",
               "SHP1016. I will reach at 12:00."]},
    {"id": "03_vague_late_by", "scenario": "two_drivers_one_slot", "clock": CLOCK_0940,
     "driver_id": "DRV013", "thread": None,
     "turns": ["I am late by one hour.", "Yes, 11:00 is right."]},
    {"id": "04_refusal_invalid_slot", "scenario": "two_drivers_one_slot", "clock": CLOCK_0940,
     "driver_id": "DRV012", "thread": None,
     "turns": ["Reaching at 11:10. Please request slot SLOT-JAI-061 for me."]},
    {"id": "05_escalation_shp1015", "scenario": "reefer_no_slot", "clock": CLOCK_1630,
     "driver_id": "DRV015", "thread": "THR005",           # the seed's own thread for this case
     "turns": ["Evening traffic. ETA 6:30. Can the reefer unload tonight?",
               "Please request any reefer slot tonight, even late."]},
]


def _messages(thread_id: str) -> list:
    saved = get_checkpointer().get({"configurable": {"thread_id": thread_id}})
    return (saved or {}).get("channel_values", {}).get("messages", [])


def _event(m) -> dict[str, Any]:
    if isinstance(m, HumanMessage):
        return {"type": "driver", "text": m.content}
    if isinstance(m, SystemMessage):
        return {"type": "system_notice", "text": m.content}
    if isinstance(m, ToolMessage):
        try:
            content = json.loads(m.content)
        except (TypeError, ValueError):
            content = m.content
        return {"type": "tool_result", "tool": m.name, "content": content}
    if isinstance(m, AIMessage):
        if m.tool_calls:
            return {"type": "tool_calls",
                    "calls": [{"name": c["name"], "args": c["args"]} for c in m.tool_calls],
                    "text": m.content or ""}
        return {"type": "llm_reply", "text": m.content}
    return {"type": type(m).__name__, "text": str(m.content)}


def _rows(conn, sql: str, *args) -> list[dict]:
    return [dict(r) for r in conn.execute(sql, args).fetchall()]


def run_chat(spec: dict[str, Any]) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="setuhaul-live-") as tmp:
        os.environ.update(APP_DB_PATH=str(Path(tmp) / "app.db"),
                          CHECKPOINT_DB_PATH=str(Path(tmp) / "checkpoints.db"),
                          APP_CLOCK=spec["clock"], AUTH_MODE="local",
                          SUPPORT_EMAILS=SUPPORT_EMAIL)
        get_settings.cache_clear()
        get_checkpointer.cache_clear()
        load_scenario(spec["scenario"])
        settings = get_settings()
        wall = SystemClock()
        record: dict[str, Any] = {
            "id": spec["id"], "scenario": spec["scenario"], "driver_id": spec["driver_id"],
            "business_clock": str(get_clock().now()), "model": settings.llm_model, "turns": [],
        }
        with open_db() as conn:
            thread = spec["thread"] or chat.start_thread(conn, spec["driver_id"], wall.now())
            record["thread_id"] = thread
            seen = len(_messages(thread))
            for n, text in enumerate(spec["turns"]):
                result = run_turn(conn, spec["driver_id"], thread, text,
                                  external_id=f"live-{spec['id']}-{n}",
                                  business_clock=get_clock(), wall_clock=wall)
                msgs = _messages(thread)
                record["turns"].append({
                    "driver": text,
                    "events": [_event(m) for m in msgs[seen:]],
                    "reply_shown_to_driver": result.reply,
                    "slot_buttons": [s.slot_id for s in result.slots],
                })
                seen = len(msgs)
            record["eta_updates_created"] = _rows(
                conn, "SELECT eta_update_id, shipment_id, source_type, declared_eta_ts, "
                      "confidence_code, note, created_at FROM eta_updates "
                      "WHERE eta_update_id LIKE 'ETA-%' ORDER BY rowid")
            record["slot_requests"] = _rows(conn, "SELECT * FROM slot_requests")
            record["escalations"] = _rows(conn, "SELECT * FROM escalations")
            if record["escalations"]:
                client = TestClient(_api())
                token = client.post("/support/login", json={"email": SUPPORT_EMAIL}).json()["token"]
                resp = client.get("/support/escalations", params={"status": "OPEN"},
                                  headers={"Authorization": f"Bearer {token}"})
                record["support_api"] = {"status_code": resp.status_code, "body": resp.json()}
        get_checkpointer().conn.close()
        get_checkpointer.cache_clear()
    return record


def _api():
    from setuhaul.api.main import app
    return app


def to_markdown(r: dict[str, Any]) -> str:
    out = [f"# {r['id']}", "",
           f"- Scenario: `{r['scenario']}` · business clock `{r['business_clock']}` · "
           f"model `{r['model']}`",
           f"- Driver: `{r['driver_id']}` · thread `{r['thread_id']}`",
           "- Produced by `scripts/live_chats.py` (real LLM, real tools, temp DB). "
           "Raw: same name `.json`.", ""]
    for i, t in enumerate(r["turns"], 1):
        out += [f"## Turn {i}", "", f"**Driver:** {t['driver']}", ""]
        for e in t["events"]:
            if e["type"] == "tool_calls":
                for c in e["calls"]:
                    out.append(f"- 🔧 **call** `{c['name']}({json.dumps(c['args'])})`")
            elif e["type"] == "tool_result":
                out.append(f"- ↩️ **result** `{e['tool']}`: `{json.dumps(e['content'])}`")
            elif e["type"] == "system_notice":
                out.append(f"- 📣 system notice: {e['text']}")
        out += ["", f"**Agent (shown to driver):** {t['reply_shown_to_driver']}", ""]
        if t["slot_buttons"]:
            out += [f"Slot buttons: {', '.join(t['slot_buttons'])}", ""]
    for key, title in (("eta_updates_created", "ETA rows written"),
                       ("slot_requests", "Slot requests"), ("escalations", "Escalations")):
        rows = r.get(key) or []
        out += [f"## {title} ({len(rows)})", ""]
        if rows:
            cols = list(rows[0])
            out += ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
            out += ["| " + " | ".join(str(row[c]).replace("|", "\\|") for c in cols) + " |"
                    for row in rows]
            out.append("")
    if "support_api" in r:
        out += ["## Support API (`GET /support/escalations?status=OPEN`)", "", "```json",
                json.dumps(r["support_api"], indent=2), "```", ""]
    return "\n".join(out)


def main(wanted: list[str]) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for spec in CHATS:
        if wanted and spec["id"] not in wanted:
            continue
        r = run_chat(spec)
        (OUT / f"{spec['id']}.json").write_text(json.dumps(r, indent=2, default=str))
        (OUT / f"{spec['id']}.md").write_text(to_markdown(r))
        print(f"{spec['id']}: {len(r['turns'])} turn(s), "
              f"{len(r['escalations'])} escalation(s) -> {OUT / spec['id']}.md")


if __name__ == "__main__":
    main(sys.argv[1:])
