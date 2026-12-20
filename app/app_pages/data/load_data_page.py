import logging
from pathlib import Path

import streamlit as st

from incident_rag.config import get_settings
from incident_rag.pipeline import run_pipeline
from lib import icons
from lib.backend import data_status, get_embedder
from lib.st_lib import page_header, show_error, show_info

LOG = logging.getLogger("load_data_page")

settings = get_settings()
# Kept in one dict that is fetched before the pipeline starts, so the result is saved even if the user
# opens another page while it runs.
state = st.session_state.setdefault("load_data", {"uploader": 0, "log": [], "error": None})


def run(uploads, *, full_reindex: bool) -> None:
    settings.ensure_dirs()
    for f in uploads:
        (settings.landing_dir / Path(f.name).name).write_bytes(f.getbuffer())
    with st.spinner("Converting, ingesting and indexing..."):
        state.update(log=[], error=None, uploader=state["uploader"] + 1)  # a new key clears the uploader
        try:
            state["log"] = run_pipeline(settings, get_embedder(), full_reindex=full_reindex).summary_lines()
        except Exception as e:  # surface mapping errors etc. to the user
            LOG.exception("Pipeline failed")
            state["error"] = str(e)
    st.rerun()


page_header("Load data", icons.LOAD_ICON, "Add incidents to the knowledge base from ServiceNow CSV exports.")

limits = []
if settings.kb_opened_before:
    limits.append(f"opened before {settings.kb_opened_before:%d %b %Y}")
if settings.kb_closed_only:
    limits.append("Resolved or Closed")
if limits:
    show_info(f"This knowledge base only accepts incidents that are {' and '.join(limits)}. Others are left out. The limits are set in `.env`.")

left, right = st.columns([3, 2], gap="large")

with left, st.container(border=True):
    st.markdown("##### Upload incidents")
    files = st.file_uploader("ServiceNow CSV exports", type=["csv"], accept_multiple_files=True, key=f"uploader-{state['uploader']}")
    st.caption("Incidents that are already loaded are updated, not duplicated.")
    if st.button("Load", type="primary", icon=icons.UPLOAD_ICON, disabled=not files):
        run(files, full_reindex=False)

with right, st.container(border=True, height="stretch"):
    st.markdown("##### Search index")
    st.caption("New data is indexed by itself. Rebuild only if search results look wrong, or after changing how text is split.")
    if st.button("Rebuild index", icon=icons.REFRESH_ICON, disabled=not data_status().incidents, help="Re-embed every incident"):
        run([], full_reindex=True)

if state["error"]:
    show_error(f"The load failed: {state['error']}")
if state["log"]:
    st.markdown("##### Last run")
    st.code("\n".join(state["log"]), language=None, wrap_lines=True)
