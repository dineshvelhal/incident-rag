"""How a ServiceNow ticket is shown on the Resolve a ticket page."""
import re

import streamlit as st

# These come first, in this order. All other fields follow by name.
FIRST = ["number", "state", "priority", "impact", "urgency", "severity", "category", "subcategory", "cmdb_ci", "business_service",
         "assignment_group", "assigned_to", "caller_id", "opened_by", "opened_at"]
# Internal to ServiceNow, so not shown.
HIDDEN = {"activity_due", "child_incidents", "correlation_display", "correlation_id", "incident_state", "knowledge", "notify", "sys_domain",
          "sys_domain_path", "sys_id", "sys_mod_count", "task_effective_number", "upon_approval", "upon_reject"}
LABELS = {"cmdb_ci": "Configuration item", "caller_id": "Caller", "opened_at": "Opened", "sla_due": "SLA due", "made_sla": "Made SLA",
          "sys_created_on": "Created", "sys_created_by": "Created by", "sys_updated_on": "Updated", "sys_updated_by": "Updated by",
          "sys_class_name": "Task type"}
TEXTS = ["short_description", "description"]


def label(field: str) -> str:
    return LABELS.get(field) or field.removeprefix("sys_").replace("_", " ").capitalize()


def plain(value: str) -> str:
    """Stop Markdown from changing a value."""
    return re.sub(r"([\\`*_{}\[\]<>()#+\-.!|~$:])", r"\\\1", value)


def show_fields(rec: dict[str, str], fields: list[str]) -> None:
    """Fields side by side as on a form, each with its label above the value. Fewer per row on a narrow screen."""
    with st.container(border=True):
        with st.grid(columns="auto", min_column_width=160, gap="small"):
            for f in fields:
                st.markdown(f":small[:gray[{label(f)}]]  \n:primary-background[{plain(rec[f])}]")


def show_ticket(rec: dict[str, str]) -> None:
    """The record laid out like a read-only form: main fields, texts in full, then all other fields except the hidden ones."""
    rec = {f: v for f, v in rec.items() if f not in HIDDEN}
    long = [f for f in rec if f not in TEXTS and ("\n" in rec[f] or len(rec[f]) > 60)]
    show_fields(rec, [f for f in FIRST if f in rec and f not in long])
    for f in [f for f in TEXTS if f in rec] + long:
        with st.container(gap=None):
            st.markdown(f":small[:gray[{label(f)}]]")
            st.text(rec[f])  # keeps line breaks
    show_fields(rec, sorted((f for f in rec if f not in (*FIRST, *TEXTS, *long)), key=label))
