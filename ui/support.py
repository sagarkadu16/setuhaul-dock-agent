"""Support team page: escalations from the driver chat. Talks to the API over HTTP only.

A separate Streamlit app from the driver chat (own port, own session), so drivers never
see it: uv run streamlit run ui/support.py --server.port 8502
"""

import os
from datetime import datetime

import httpx
import streamlit as st

from cognito_login import CognitoLogin, LoginError

API_URL = os.getenv("SETUHAUL_API_URL", "http://localhost:8000")
TIMEOUT_S = 15
REFRESH_EVERY = "15s"
LEVEL_BADGE = {"HANDOFF": "🔴 Hand-off", "REVIEW": "🟡 Review"}
CATEGORY_LABEL = {
    "EMERGENCY": "Emergency",
    "NO_VALID_SLOT": "No valid slot",
    "PROMPT_INJECTION": "Possible prompt injection",
    "AGENT_FAILURE": "Assistant keeps failing",
}

st.set_page_config(page_title="SetuHaul Support", page_icon="🛟", layout="wide")


def api(method: str, path: str, **kwargs) -> httpx.Response:
    headers = {"Authorization": f"Bearer {st.session_state.token}"} if "token" in st.session_state else {}
    r = httpx.request(method, f"{API_URL}{path}", headers=headers, timeout=TIMEOUT_S, **kwargs)
    if r.status_code == 401 and "token" in st.session_state:   # expired: log in again
        st.session_state.clear()
        st.rerun()
    return r


@st.cache_data(ttl=300, show_spinner=False)
def auth_config() -> dict:
    r = httpx.get(f"{API_URL}/auth/config", timeout=10)
    r.raise_for_status()
    return r.json()


@st.cache_resource
def cognito(region: str, client_id: str) -> CognitoLogin:
    return CognitoLogin(region, client_id)


# --- Login -------------------------------------------------------------------------

def local_login_view() -> None:
    with st.form("login"):
        email = st.text_input("Support email")
        submitted = st.form_submit_button("Log in")
    if not submitted:
        return
    r = api("POST", "/support/login", json={"email": email})
    if r.status_code != 200:
        st.error("This email is not on the support list.")
        return
    st.session_state.update(token=r.json()["token"], user=r.json()["email"])
    st.rerun()


def cognito_login_view(cfg: dict) -> None:
    login = cognito(cfg["region"], cfg["client_id"])
    challenge = st.session_state.get("otp")
    if challenge is None:
        with st.form("email"):
            email = st.text_input("Support email")
            sent = st.form_submit_button("Send me a code")
        if sent and email.strip():
            try:
                st.session_state.otp = login.start(email.strip())
            except LoginError as e:
                st.error(str(e))
                return
            st.rerun()
        return

    st.info(f"If {challenge.email} is registered, we've emailed it a sign-in code.")
    with st.form("code"):
        code = st.text_input("Code", max_chars=10)
        submitted = st.form_submit_button("Log in")
    if not submitted or not code.strip():
        return
    try:
        tokens = login.verify(challenge, code)
    except LoginError as e:
        st.error(str(e))
        return
    del st.session_state.otp
    st.session_state.token = tokens.access_token
    me = api("GET", "/support/me")
    if me.status_code != 200:                    # a driver account, not in the support group
        st.session_state.clear()
        st.error("This account is not a support account.")
        return
    st.session_state.user = me.json()["user"]
    st.rerun()


# --- Escalations -------------------------------------------------------------------

def when(iso: str) -> str:
    return datetime.fromisoformat(iso).astimezone().strftime("%d %b %H:%M")


def escalation_card(e: dict) -> None:
    with st.container(border=True):
        top = st.columns([2, 2, 1, 2])
        top[0].markdown(f"**#{e['id']} · {LEVEL_BADGE[e['level']]}**")
        top[1].markdown(f"**{CATEGORY_LABEL[e['category']]}**")
        top[2].markdown(f"`{e['severity']}`")
        top[3].caption(f"{when(e['created_at'])} · driver {e['driver_id']}"
                       f"{' · ' + e['shipment_id'] if e['shipment_id'] else ''}")
        st.text(e["summary"])                    # driver's words inside: plain text, never markdown

        if e["status"] == "RESOLVED":
            st.caption(f"✅ Resolved by {e['resolved_by']} at {when(e['resolved_at'])}")
            st.text(e["resolution_note"] or "")
            return
        if e["level"] == "HANDOFF":
            st.caption("The assistant won't request slots for this delivery until you resolve it.")
        with st.form(f"resolve-{e['id']}", clear_on_submit=True):
            note = st.text_input("What did you do?", key=f"note-{e['id']}", max_chars=1000)
            if st.form_submit_button("Mark resolved") and note.strip():
                r = api("POST", f"/support/escalations/{e['id']}/resolve", json={"note": note})
                if r.status_code == 409:
                    st.warning("Someone already resolved this one.")
                elif r.status_code != 200:
                    st.error("Couldn't resolve it. Please try again.")
                st.rerun()


@st.fragment(run_every=REFRESH_EVERY)
def escalation_list(status: str) -> None:
    """Refreshes on its own, so a new emergency shows up without a page reload."""
    try:
        r = api("GET", "/support/escalations", params={"status": status})
    except httpx.HTTPError:
        st.error("Can't reach the server. Retrying…")
        return
    if r.status_code != 200:
        st.error("Couldn't load escalations.")
        return
    items = r.json()["escalations"]
    handoffs = sum(1 for e in items if e["status"] == "OPEN" and e["level"] == "HANDOFF")
    st.caption(f"{len(items)} shown · {handoffs} open hand-off(s) · refreshes every {REFRESH_EVERY}")
    if not items:
        st.success("Nothing here. 🎉")
    for e in items:
        escalation_card(e)


def support_view() -> None:
    with st.sidebar:
        st.subheader("🛟 SetuHaul support")
        st.caption(st.session_state.user)
        status = st.radio("Show", ["OPEN", "RESOLVED", "ALL"],
                          format_func=lambda s: {"OPEN": "Open", "RESOLVED": "Resolved", "ALL": "All"}[s])
        if st.button("Log out", width="stretch"):
            st.session_state.clear()
            st.rerun()
    st.title("Escalations")
    escalation_list(status)


if "token" in st.session_state and "user" in st.session_state:
    support_view()
else:
    st.title("SetuHaul support")
    try:
        cfg = auth_config()
    except httpx.HTTPError:
        st.error("Can't reach the server. Is the API running?")
        st.stop()
    if cfg["mode"] == "cognito":
        cognito_login_view(cfg)
    else:
        local_login_view()
