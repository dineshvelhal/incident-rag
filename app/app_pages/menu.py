"""Page registry. The only place pages are registered; add new pages here."""
import streamlit as st

from lib import icons

# `help` is the tooltip shown when hovering the page in the menu.
home_page = st.Page("app_pages/home/home_page.py", title="Home", icon=icons.HOME_ICON, default=True, help="What is loaded, and where to go next")
chat_page = st.Page("app_pages/assistant/chat_page.py", title="Ask the analyst", icon=icons.CHAT_ICON, url_path="chat",
                    help="Ask about past incidents and trends")
resolve_page = st.Page("app_pages/assistant/resolve_page.py", title="Resolve a ticket", icon=icons.RESOLVE_ICON, url_path="resolve",
                       help="Step-by-step resolution from past incidents")
load_data_page = st.Page("app_pages/data/load_data_page.py", title="Load data", icon=icons.LOAD_ICON, url_path="load-data",
                         help="Upload ServiceNow CSV exports and rebuild the search index")
table_history_page = st.Page("app_pages/data/table_history_page.py", title="Table history", icon=icons.HISTORY_ICON, url_path="table-history",
                             help="Versions of the Delta tables")
test_scores_page = st.Page("app_pages/assistant/test_scores_page.py", title="Test scores", icon=icons.SCORE_ICON, url_path="test-scores",
                           visibility="hidden",  # not in the menu; open /test-scores by address
                           help="How well tickets are resolved, measured on the 100 test tickets")
llm_rag_settings_page = st.Page("app_pages/settings/llm_rag_settings_page.py", title="LLM & RAG settings", icon=icons.SETTINGS_ICON,
                                url_path="settings", help="Model, search and knowledge base settings in use")


def all_pages() -> dict:
    """Menu sections in display order."""
    return {
        "Home": [home_page],
        "Assistant": [chat_page, resolve_page, test_scores_page],
        "Data": [load_data_page, table_history_page],
        "Settings": [llm_rag_settings_page],
    }
