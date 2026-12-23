"""How a ServiceNow ticket is shown on the Resolve a ticket page."""
import re

import streamlit as st

# These come first, in this order. All other fields follow by name.
FIRST = ["number", "state", "priority", "impact", "urgency", "severity", "category", "subcategory", "cmdb_ci", "business_service",
         "assignment_group", "assigned_to", "caller_id", "opened_by", "opened_at"]
LABELS = {"cmdb_ci": "Configuration item", "caller_id": "Caller", "opened_at": "Opened", "sla_due": "SLA due", "made_sla": "Made SLA",
          "sys_created_on": "Created", "sys_created_by": "Created by", "sys_updated_on": "Updated", "sys_updated_by": "Updated by",
          "sys_mod_count": "Updates", "sys_class_name": "Task type", "sys_id": "Sys ID"}
TEXTS = ["short_description", "description"]


def label(field: str) -> str:
    return LABELS.get(field) or field.removeprefix("sys_").replace("_", " ").capitalize()


def plain(value: str) -> str:
    """Stop Markdown from changing a value in a table."""
    return re.sub(r"([\\`*_{}\[\]<>()#+\-.!|~$:])", r"\\\1", value)


def show_ticket(rec: dict[str, str]) -> None:
    """Every field of the record: texts in full, the rest in two tables side by side."""
    long = [f for f in rec if f not in TEXTS and ("\n" in rec[f] or len(rec[f]) > 60)]
    for f in [f for f in TEXTS if f in rec] + long:
        st.caption(label(f))
        st.text(rec[f])
    short = [f for f in FIRST if f in rec and f not in long]
    short += sorted((f for f in rec if f not in (*FIRST, *TEXTS, *long)), key=label)
    half = (len(short) + 1) // 2
    for column, fields in zip(st.columns(2), (short[:half], short[half:])):
        if fields:
            column.table({label(f): plain(rec[f]) for f in fields}, border="horizontal")
