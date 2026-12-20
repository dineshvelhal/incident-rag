import streamlit as st

from incident_rag.config import get_settings
from incident_rag.lake.store import table_history
from lib import icons
from lib.settings_view import index_build_card, index_search_card
from lib.st_lib import page_header, show_time

page_header("Table history", icons.HISTORY_ICON, "Every load creates a new version of the Delta tables. Newest first.")

settings = get_settings()
for title, about, path in (
    ("🥈 Incidents (silver)", "One row per incident.", settings.silver_path),
    ("🥇 Search index (gold)", "Incident text split into chunks, with embeddings.", settings.gold_path),
):
    st.markdown(f"##### {title}")
    st.caption(about)
    history = table_history(str(path), 20)
    if history:
        st.dataframe(
            [{"version": h["version"], "time": show_time(h["timestamp"]), "operation": h["operation"], **h["metrics"]} for h in history],
            hide_index=True,
        )
    else:
        st.write("No versions yet.")

# The settings behind the search index, shown under its table
build, search = st.columns(2)
with build:
    index_build_card()
with search:
    index_search_card()
