import streamlit as st

from lib import icons, settings
from lib.backend import data_status
from lib.st_lib import page_header, show_info, show_time

page_header(settings.APP_NAME, icons.HOME_ICON, settings.APP_DESCRIPTION)

status = data_status()
if not status.incidents:
    show_info("No incidents loaded yet. Open **Load data** to upload a ServiceNow CSV export.")

with st.grid(columns="auto", min_column_width=220, gap="medium"):
    st.metric("Incidents", f"{status.incidents:,}", icon=icons.DATABASE_ICON, border=True)
    st.metric("Text chunks indexed", f"{status.chunks:,}", icon=icons.INDEX_ICON, border=True, help="Incidents are split into chunks for searching")
    st.metric("Data last changed", show_time(status.last_load)[:10], icon=icons.CALENDAR_ICON, border=True, help=show_time(status.last_load))

st.space("small")
st.markdown("##### Where to go")
with st.grid(columns="auto", min_column_width=260, gap="medium", border=True):
    with st.container():
        st.page_link("app_pages/assistant/chat_page.py", label="Ask the analyst", icon=icons.CHAT_ICON)
        st.caption("Find similar past incidents, what fixed them, and trends. Answers cite incident numbers.")
    with st.container():
        st.page_link("app_pages/assistant/resolve_page.py", label="Resolve a ticket", icon=icons.RESOLVE_ICON)
        st.caption("Get a step-by-step resolution for a new ticket, taken from past incidents.")
    with st.container():
        st.page_link("app_pages/data/load_data_page.py", label="Load data", icon=icons.LOAD_ICON)
        st.caption("Upload ServiceNow CSV exports or rebuild the search index.")
    with st.container():
        st.page_link("app_pages/data/table_history_page.py", label="Table history", icon=icons.HISTORY_ICON)
        st.caption("See when the incident and search tables changed, and how.")
    with st.container():
        st.page_link("app_pages/settings/llm_rag_settings_page.py", label="LLM & RAG settings", icon=icons.SETTINGS_ICON)
        st.caption("See the model, search and knowledge base settings in use.")
