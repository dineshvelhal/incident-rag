import streamlit as st

from lib import icons
from lib.backend import data_status, get_bundle, has_credentials
from lib.chat_lib import answer, get_chat, new_conversation, render_message
from lib.st_lib import page_header, show_info, show_warning

SAMPLE_QUESTIONS = [
    "Email is down for a whole office. Have we seen this before and what fixed it?",
    "How many incidents are still open, by priority?",
    "Which configuration items have the most incidents, and how long do they take to resolve?",
    "Find incidents similar to the most recent P1.",
]

chat = get_chat()

page_header("Ask the analyst", icons.CHAT_ICON, "Ask about past ServiceNow incidents. Answers are grounded in the loaded incidents and cite incident numbers.")

if not has_credentials():
    show_warning("Set `ANTHROPIC_API_KEY` in the `.env` file at the project root, then restart the app.")
if not data_status().incidents:
    show_info("No incidents loaded yet. Open **Load data** to upload a ServiceNow CSV export.")

prompt = st.chat_input("Describe a problem or ask about incident trends...")

if chat["messages"]:
    with st.container(horizontal=True, horizontal_alignment="right"):
        st.button("New conversation", icon=icons.ADD_ICON, type="tertiary", on_click=new_conversation)
elif not prompt:
    samples = st.empty()  # emptied once a question is picked
    with samples.container():
        st.markdown("##### Try one of these")
        for q in SAMPLE_QUESTIONS:
            if st.button(q, key=f"sample-{q}"):
                prompt = q
    if prompt:
        samples.empty()

for message in chat["messages"]:
    render_message(message)

if prompt:
    chat["messages"].append({"role": "user", "content": prompt})
    render_message(chat["messages"][-1])
    answer(get_bundle().agent, chat, prompt)
    st.rerun()
