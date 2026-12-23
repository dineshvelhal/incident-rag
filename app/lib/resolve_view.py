"""How a resolution is shown, on the Resolve a ticket and Test scores pages."""
import streamlit as st

from incident_rag.agent.resolve import Resolution


def show_resolution(r: Resolution) -> None:
    if r.check_first:
        st.markdown(f"**Check first:** {r.check_first}")
    for n, o in enumerate(r.options, 1):
        with st.container(border=True):
            st.markdown(f"##### {f'Cause {n}: ' if len(r.options) > 1 else ''}{o.cause}")
            st.badge("Permanent fix" if o.permanent else "Workaround", color="green" if o.permanent else "orange")
            st.markdown("\n".join(f"{i}. {s.action} :gray[({', '.join(s.incidents[:3])})]" for i, s in enumerate(o.steps, 1)))
            st.markdown(f"**Verify:** {o.verify}")
            if o.replaces:
                st.caption(f"Replaces: {o.replaces}")
