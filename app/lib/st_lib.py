"""Common Streamlit helpers: page setup, sidebar, footer, messages and headings."""
import logging

import streamlit as st

from incident_rag.config import get_settings
from lib import icons, settings
from lib.backend import data_status, has_credentials

LOG = logging.getLogger(__name__)


@st.cache_resource
def setup_logging() -> None:
    """Configure logging once per process (cache_resource stops it re-running on every rerun)."""
    logging.basicConfig(level=settings.LOG_LEVEL, format=settings.LOG_FORMAT, handlers=[logging.StreamHandler()], force=True)
    for noisy in ("httpx", "httpx2"):  # one line per HTTP request
        logging.getLogger(noisy).setLevel(logging.WARNING)
    LOG.info(f"{settings.APP_NAME} v{settings.APP_VERSION} starting")


def configure_page() -> None:
    """Page title, icon, layout and the top-right menu. Must be the first Streamlit call of each run."""
    about = f"**{settings.APP_NAME}** v{settings.APP_VERSION}\n\n{settings.APP_DESCRIPTION}"
    st.set_page_config(page_title=settings.APP_NAME, page_icon=settings.LOGO_ICON_IMAGE, layout="wide", menu_items={"About": about})


def compact_top_padding() -> None:
    """Less space above the title on every page. Streamlit's own top padding is 6rem."""
    # Streamlit's top bar is just under 4rem high and covers the page. While the sidebar is open, the bar holds only the
    # menu on the right, so it is made see-through and lets clicks pass. While the sidebar is closed, the bar also holds
    # the logo and the button to open it, so the title has to stay below.
    st.html("""<style>
      div.stMainBlockContainer { padding-top: 4rem; }
      .stApp:not(:has([data-testid="stExpandSidebarButton"])) {
        div.stMainBlockContainer { padding-top: 2rem; }
        [data-testid="stHeader"] { background: transparent; pointer-events: none; }
        [data-testid="stHeader"] :is(button, a, [data-testid="stMainMenu"]) { pointer-events: auto; }
      }
    </style>""")


def configure_sidebar() -> None:
    """Logo and one status caption. Streamlit puts the page menu between them."""
    st.logo(settings.LOGO_IMAGE, icon_image=settings.LOGO_ICON_IMAGE, size=settings.LOGO_SIZE, icon_size="large")
    s, status = get_settings(), data_status()
    lines, notes = [], []
    if status.incidents:
        lines.append(f":green[{icons.DATABASE_ICON} {status.incidents:,} incidents]")
        notes.append(f"Incidents last changed {show_time(status.last_load)}.")
    else:
        lines.append(f":orange[{icons.DATABASE_ICON} No incidents loaded]")
        notes.append("Open Load data to add incidents.")
    if status.chunks:
        lines.append(f":green[{icons.INDEX_ICON} Search index ready]")
        notes.append(f"{status.chunks:,} text chunks indexed.")
    else:
        lines.append(f":orange[{icons.INDEX_ICON} Search index empty]")
    if has_credentials():
        lines.append(f":green[{icons.KEY_ICON} API key set]")
        notes.append("The API key is present. It has not been tested.")
    else:
        lines.append(f":red[{icons.KEY_ICON} API key missing]")
        notes.append("Set ANTHROPIC_API_KEY in the .env file.")
    lines.append(f"Model: `{s.llm_model}` · Effort: `{s.effort}` \n Version: {settings.APP_VERSION}")
    notes.append("Last line: model, effort and app version.")
    with st.sidebar:
        with st.container(border=True):
            st.caption("  \n".join(lines), help="\n\n".join(notes))  # one caption, to save vertical space


def page_footer() -> None:
    """Author credit at the bottom of the window. On the chat page it sits below the message box."""
    if not settings.APP_AUTHOR:
        return
    author = f"[{settings.APP_AUTHOR}]({settings.APP_AUTHOR_URL})" if settings.APP_AUTHOR_URL else settings.APP_AUTHOR
    st.html("""<style>
      .stBottom > div {
        background-image: linear-gradient(rgba(128, 138, 160, 0.12), rgba(128, 138, 160, 0.12));
        border-top: 1px solid rgba(128, 138, 160, 0.25);
      }
      [data-testid="stBottomBlockContainer"] { padding-top: 0.5rem; padding-bottom: 0.5rem; }
    </style>""")
    with st.bottom, st.container(horizontal=True, horizontal_alignment="center"):
        st.caption(f"Developed by {author}")


def track_page_switch(page_title: str) -> None:
    """Log when the user moves to another page."""
    previous = st.session_state.get("current_page")
    if previous != page_title:
        LOG.info(f"Page switch: [{previous}] -> [{page_title}]")
        st.session_state["current_page"] = page_title


def page_header(title: str, icon: str, caption: str | None = None) -> None:
    """Standard page heading used by every page."""
    st.subheader(f"{icon} {title}", divider="blue")  # "blue" is the accent colour, see config.toml
    if caption:
        st.caption(caption)


def show_time(iso: str | None) -> str:
    """'2026-12-19T15:13:40' -> '2026-12-19 15:13'"""
    return iso[:16].replace("T", " ") if iso else "never"


def show_info(message: str) -> None:
    st.info(message, icon=icons.INFO_ICON)


def show_warning(message: str) -> None:
    st.warning(message, icon=icons.WARNING_ICON)


def show_error(message: str) -> None:
    """Red error box; also logged."""
    st.error(message, icon=icons.ERROR_ICON)
    LOG.error(message)
