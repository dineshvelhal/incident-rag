import logging

import streamlit as st

from incident_rag.agent.resolve import TITLES, to_markdown
from incident_rag.servicenow.client import ServiceNowError
from incident_rag.servicenow.ticket import to_ticket
from lib import icons
from lib.backend import data_status, get_resolver, has_credentials, open_tickets, read_ticket
from lib.copy_button import copy_button
from lib.resolve_view import show_resolution
from lib.st_lib import page_header, show_error, show_info, show_warning
from lib.ticket_view import show_ticket

LOG = logging.getLogger("resolve_page")
DONE = {
    "search": "Found similar incidents",
    "diagnose": "Compared the ticket with their causes",
    "newer": "Looked for newer fixes",
    "write": "Wrote the steps",
    "check": "Checked every step against the records",
}

# One dict, so that the ticket and result are kept when the user opens another page and comes back.
state = st.session_state.setdefault("resolve-state", {"record": None, "result": None, "error": None, "expanded": True})


def load_ticket() -> None:
    state.update(record=None, result=None, error=None, expanded=True)
    try:
        state["record"] = read_ticket(st.session_state["resolve-number"])
    except ServiceNowError as e:
        state["error"] = str(e)


def close_ticket() -> None:
    """Make room for the progress and the result."""
    state["expanded"] = False


def show_result(r) -> None:
    box = {"clear_match": st.success, "several_causes": st.warning, "no_precedent": st.info}[r.verdict]
    box(f"**{TITLES[r.verdict]}.** {r.resolution.summary if r.resolution else r.reasoning}")
    if not r.resolution:
        st.caption("No steps are given, because no past incident supports any. The closest incidents are below, for reference only.")
    else:
        show_resolution(r.resolution)
        if r.warnings:
            show_warning("Not confirmed by the records:\n" + "\n".join(f"- {w}" for w in r.warnings))
        copy_button(to_markdown(r), key="resolve-copy")
    with st.expander("Similar incidents"):
        used = {i: n for n, c in enumerate(r.causes, 1) for i in c.incidents}
        st.dataframe(
            [
                {
                    "incident": h["incident_id"],
                    "summary": h.get("short_description"),
                    "opened": str(h.get("opened_at", ""))[:10],
                    "similarity": h.get("cosine_similarity"),
                    "used for": f"cause {used[h['incident_id']]}" if h["incident_id"] in used else "",
                }
                for h in r.similar
            ],
            column_config={
                "incident": st.column_config.Column(width=90),
                "summary": st.column_config.Column(width=270),
                "opened": st.column_config.Column(width=85),
                "similarity": st.column_config.ProgressColumn(width=140, format="percent", min_value=0, max_value=1, help="How close the meaning is to the ticket"),
                "used for": st.column_config.Column(width=75),
            },
            hide_index=True,
        )


page_header("Resolve a ticket", icons.RESOLVE_ICON, "Get a step-by-step resolution for a new ticket. Every step comes from past incidents and cites them.")

if not has_credentials():
    show_warning("Set `ANTHROPIC_API_KEY` in the `.env` file at the project root, then restart the app.")
status = data_status()
if not status.incidents:
    show_info("No incidents loaded yet. Open **Load data** to upload a ServiceNow CSV export.")
    st.stop()

try:
    tickets = open_tickets()
except ServiceNowError as e:
    show_error(f"The open tickets could not be read from ServiceNow. {e}")
    st.stop()
if not tickets:
    show_info("ServiceNow has no open tickets.")
    st.stop()

record = state["record"]
numbers = list(tickets)
with st.container(horizontal=True, vertical_alignment="bottom"):
    st.selectbox("Open tickets in ServiceNow", numbers, format_func=lambda n: f"{n} - {tickets.get(n, '')}", key="resolve-number",
                 index=numbers.index(record["number"]) if record and record["number"] in tickets else 0, help="Newest first. Type to search.")
    st.button("Get ticket", icon=icons.DOWNLOAD_ICON, on_click=load_ticket)

go = False
if record:
    ticket = to_ticket(record)
    with st.expander(f"Ticket {ticket.number}", expanded=state["expanded"]):
        show_ticket(record)
    # The search is limited to the ticket's application, if the history has incidents for it.
    if ticket.ci not in get_resolver().store.distinct_values("cmdb_ci", 200):
        why = f"The history has no incidents for {ticket.ci}" if ticket.ci else "This ticket has no configuration item"
        st.caption(f"{why}, so all past incidents are searched.")
        ticket.ci = None
    go = st.button("Find a resolution", type="primary", icon=icons.RESOLVE_ICON, disabled=not has_credentials(), on_click=close_ticket)

if go:
    state.update(result=None, error=None)
    with st.status("Searching past incidents...", expanded=True) as box:
        try:
            resolver = get_resolver()
            for step, so_far in resolver.stream(ticket):
                box.write(f"{icons.SUCCESS_ICON} {DONE[step]}")
                box.update(label="Working...")
            state["result"] = resolver.result(so_far)
        except Exception as e:  # shown to the user below
            LOG.exception("The resolution failed")
            state["error"] = f"The resolution failed: {e}"
    st.rerun()

if state["error"]:
    show_error(state["error"])
if state["result"]:
    show_result(state["result"])
