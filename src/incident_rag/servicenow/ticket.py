"""Read open incidents from ServiceNow, to resolve them. Nothing is saved to the knowledge base."""

from __future__ import annotations

import re

from incident_rag.agent.resolve import Ticket
from incident_rag.servicenow.client import ServiceNowClient, ServiceNowError

OPEN = "stateNOT IN6,7,8"  # not Resolved, Closed or Canceled


def list_open(client: ServiceNowClient) -> dict[str, str]:
    """Number and short description of the open incidents, newest first."""
    rows = list(client.query("incident", OPEN, ["number", "short_description", "opened_at"]))
    rows.sort(key=lambda r: (r.get("opened_at") or "", r["number"]), reverse=True)
    return {r["number"]: r.get("short_description") or "" for r in rows}


def fetch_record(client: ServiceNowClient, number: str) -> dict[str, str]:
    """All fields of one incident that have a value and that the login may read, as shown in ServiceNow."""
    number = number.strip().upper()
    if not re.fullmatch(r"INC\d+", number):  # it becomes part of a query
        raise ServiceNowError("An incident number looks like INC0010001.")
    rec = next(client.query("incident", f"number={number}", display="true", page=1), None)
    if rec is None:
        raise ServiceNowError(f"{number} was not found in ServiceNow.")
    return {k: str(v) for k, v in rec.items() if v not in ("", None)}


def to_ticket(rec: dict[str, str]) -> Ticket:
    return Ticket(rec.get("short_description", ""), rec.get("description", ""), rec.get("cmdb_ci"), rec["number"])


def fetch_ticket(client: ServiceNowClient, number: str) -> Ticket:
    return to_ticket(fetch_record(client, number))
