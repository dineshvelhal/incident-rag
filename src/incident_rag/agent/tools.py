"""Tools the agent can call. Each returns compact JSON text for the model to read.

Tools are built by a factory so they close over one store and one search engine, which keeps them
testable (pass in fakes) and avoids module-level globals.
"""

from __future__ import annotations

import json
from typing import Literal

from langchain_core.tools import BaseTool, tool

from incident_rag.lake.store import IncidentStore
from incident_rag.rag.retriever import IncidentSearch, SearchFilters

GroupBy = Literal[
    "priority", "state", "category", "subcategory", "cmdb_ci", "business_service",
    "assignment_group", "assigned_to", "close_code", "opened_month",
]


def _dump(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, default=str)


def build_tools(store: IncidentStore, search: IncidentSearch) -> list[BaseTool]:
    @tool(parse_docstring=True)
    def search_incidents(
        query: str,
        ci: str | None = None,
        priority: str | None = None,
        state: str | None = None,
        category: str | None = None,
        assignment_group: str | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        k: int = 5,
    ) -> str:
        """Search past incidents by meaning and keywords. Use for symptoms, error messages, "have we seen this before", "how was X fixed".

        Args:
            query: Natural-language description of the problem, symptoms or error text.
            ci: Optional configuration item or business service name (substring match, e.g. "EXCH" or "SAP").
            priority: Optional priority filter, P1 to P5.
            state: Optional state filter: New, In Progress, On Hold, Resolved, Closed or Canceled.
            category: Optional category filter (substring match).
            assignment_group: Optional assignment group filter (substring match).
            date_from: Optional ISO date (YYYY-MM-DD); only incidents opened on or after it.
            date_to: Optional ISO date (YYYY-MM-DD); only incidents opened on or before it.
            k: Number of incidents to return (1-15).
        """
        filters = SearchFilters(ci, priority, state, category, assignment_group, date_from, date_to)
        try:
            hits = search.search(query, filters, max(1, min(k, 15)))
        except FileNotFoundError as e:
            return _dump({"error": str(e)})
        if not hits:
            return _dump({"results": [], "note": "No incidents matched. Try a broader query or fewer filters."})
        return _dump({"results": [h.to_dict() for h in hits]})

    @tool(parse_docstring=True)
    def get_incident(incident_number: str) -> str:
        """Fetch the full record of one incident: all fields, description, work notes and resolution.

        Args:
            incident_number: The ServiceNow incident number, e.g. INC0010001.
        """
        try:
            rec = store.get_incident(incident_number)
        except FileNotFoundError as e:
            return _dump({"error": str(e)})
        if rec is None:
            return _dump({"error": f"Incident {incident_number} not found."})
        return _dump(rec)

    @tool(parse_docstring=True)
    def find_similar_incidents(incident_number: str, k: int = 5) -> str:
        """Find incidents most similar to a given incident (likely recurrences or the same root cause).

        Args:
            incident_number: The ServiceNow incident number to compare against, e.g. INC0010001.
            k: Number of similar incidents to return (1-15).
        """
        try:
            hits = search.similar_to(incident_number, max(1, min(k, 15)))
        except KeyError:
            return _dump({"error": f"Incident {incident_number} is not in the search index."})
        except FileNotFoundError as e:
            return _dump({"error": str(e)})
        return _dump({"incident": incident_number, "similar": [h.to_dict(max_chars=600) for h in hits]})

    @tool(parse_docstring=True)
    def incident_stats(
        group_by: GroupBy | None = None,
        ci: str | None = None,
        priority: str | None = None,
        state: str | None = None,
        category: str | None = None,
        assignment_group: str | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        open_only: bool = False,
    ) -> str:
        """Count and time incidents. Use for "how many", "which group/CI has the most", trends by month and time-to-resolve.

        Returns, per group (or overall when group_by is omitted): incidents, open, resolved_or_closed,
        mean_hours_to_resolve, median_hours_to_resolve, first_opened, last_opened.

        Args:
            group_by: Optional column to group by. opened_month groups by YYYY-MM of the open date.
            ci: Optional configuration item or business service filter (substring match).
            priority: Optional priority filter, P1 to P5.
            state: Optional exact state filter.
            category: Optional category filter (substring match).
            assignment_group: Optional assignment group filter (substring match).
            date_from: Optional ISO date (YYYY-MM-DD); incidents opened on or after it.
            date_to: Optional ISO date (YYYY-MM-DD); incidents opened on or before it.
            open_only: If true, only incidents not yet Resolved, Closed or Canceled.
        """
        try:
            rows = store.stats(
                group_by, ci=ci, priority=priority, state=state, category=category,
                assignment_group=assignment_group, date_from=date_from, date_to=date_to, open_only=open_only,
            )
        except (FileNotFoundError, ValueError) as e:
            return _dump({"error": str(e)})
        return _dump({"group_by": group_by, "rows": rows})

    return [search_incidents, get_incident, find_similar_incidents, incident_stats]
