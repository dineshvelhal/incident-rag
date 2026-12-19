"""Pull the historical tickets from ServiceNow into the landing folder, in the CSV shape the converter reads.

Test tickets are never requested. `lake.ingest` rejects them as well if they arrive another way.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from incident_rag.config import Settings
from incident_rag.servicenow.client import ServiceNowClient, ServiceNowError
from incident_rag.servicenow.loader import HISTORY_PREFIX, TAG

# Columns where the stored value matters (codes, UTC dates), and those where the label does.
VALUE_FIELDS = ["number", "opened_at", "resolved_at", "closed_at", "sys_updated_on", "priority", "impact", "urgency", "state"]
LABEL_FIELDS = ["category", "subcategory", "cmdb_ci", "business_service", "assignment_group", "assigned_to", "caller_id",
                "short_description", "description", "close_code", "close_notes", "work_notes"]
DATES = {"opened_at", "resolved_at", "closed_at", "sys_updated_on"}
# "2026-12-19 10:00:00 - System Administrator (Work notes)", added by ServiceNow above each journal entry
_JOURNAL_HEADER = re.compile(r"^\d{1,4}[-/.]\d{1,2}[-/.]\d{1,4} \d{1,2}:\d{2}:\d{2}.* - .+ \([^)]+\)\s*$\n?", re.MULTILINE)


def to_row(rec: dict) -> dict[str, str]:
    row = {}
    for f in VALUE_FIELDS:
        v = rec[f]["value"] or ""
        # The stored value is UTC. Write the offset out, so that the converter does not apply the source time zone.
        row[f] = v.replace(" ", "T") + "+00:00" if v and f in DATES else v
    for f in LABEL_FIELDS:
        row[f] = rec[f]["display_value"] or ""
    row["work_notes"] = _JOURNAL_HEADER.sub("", row["work_notes"].replace("\r\n", "\n")).strip()
    return row


def pull_history(client: ServiceNowClient, settings: Settings) -> tuple[Path, int]:
    """Writes one CSV of resolved and closed historical tickets. Returns (path, count)."""
    query = f"correlation_idSTARTSWITH{HISTORY_PREFIX}^correlation_display={TAG}^stateIN6,7"
    recs = list(client.query("incident", query, VALUE_FIELDS + LABEL_FIELDS + ["correlation_id"], display="all", page=100))
    if not recs:
        raise ServiceNowError("No historical dataset tickets found on the instance. Run `incident-rag dataset load` first.")
    stray = [r["number"]["value"] for r in recs if not r["correlation_id"]["value"].startswith(HISTORY_PREFIX) or r["state"]["value"] not in ("6", "7")]
    if stray:
        raise ServiceNowError(f"The instance returned tickets that were not asked for: {stray[:5]}")
    settings.ensure_dirs()
    path = settings.landing_dir / f"servicenow_history_{datetime.now(timezone.utc):%Y%m%dT%H%M%S}.csv"
    pd.DataFrame([to_row(r) for r in recs]).to_csv(path, index=False, encoding="utf-8-sig")
    return path, len(recs)
