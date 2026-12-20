import streamlit as st

from lib import icons
from lib.settings_view import index_build_card, index_search_card, knowledge_base_card, llm_card
from lib.st_lib import page_header

page_header("LLM & RAG settings", icons.SETTINGS_ICON, "The settings in use now. To change one, edit `.env` and restart the app.")

for row in ((llm_card, knowledge_base_card), (index_build_card, index_search_card)):
    for column, card in zip(st.columns(2), row):
        with column:
            card()
