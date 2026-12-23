"""Application entry point: `streamlit run app/streamlit_app.py`.

Runs on every rerun, before the selected page. Pages are registered in `app_pages/menu.py`.
"""
import streamlit as st

from app_pages.menu import all_pages
from lib.st_lib import configure_page, configure_sidebar, compact_top_padding, page_footer, setup_logging, track_page_switch

setup_logging()
configure_page()
compact_top_padding()
configure_sidebar()

page = st.navigation(all_pages(), position="sidebar", expanded=True)
track_page_switch(page.title)
page.run()
page_footer()
