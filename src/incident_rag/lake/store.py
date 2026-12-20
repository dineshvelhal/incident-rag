"""Read side of the silver table: lookups, aggregates (DuckDB over Arrow) and Delta history.

The table is loaded into memory as Arrow and cached by Delta version, so a new ingest is picked up
on the next call without a restart. DuckDB queries that Arrow table directly (zero copy), which
avoids needing DuckDB's delta extension to be downloaded at runtime.
"""

from __future__ import annotations

import threading
from datetime import date, datetime
from typing import Any

import duckdb
import pyarrow as pa
from deltalake import DeltaTable

from incident_rag.config import Settings

# Whitelists for incident_stats: the LLM can choose among these, never send SQL.
GROUP_BY_COLUMNS = {
    "priority": "priority",
    "state": "state",
    "category": "category",
    "subcategory": "subcategory",
    "cmdb_ci": "cmdb_ci",
    "business_service": "business_service",
    "assignment_group": "assignment_group",
    "assigned_to": "assigned_to",
    "close_code": "close_code",
    "opened_month": "strftime(opened_at, '%Y-%m')",
}
CLOSED_STATES = ("Resolved", "Closed", "Canceled")


def _jsonable(v: Any) -> Any:
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    if isinstance(v, float):
        return round(v, 2)
    return v


class IncidentStore:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._lock = threading.Lock()
        self._version: int | None = None
        self._table: pa.Table | None = None

    # -- loading -----------------------------------------------------------------------------------
    @property
    def path(self) -> str:
        return str(self.settings.silver_path)

    def exists(self) -> bool:
        return DeltaTable.is_deltatable(self.path)

    def table(self) -> pa.Table:
        if not self.exists():
            raise FileNotFoundError("No incident data yet. Upload a ServiceNow CSV export and run the pipeline.")
        with self._lock:
            dt = DeltaTable(self.path)
            if self._table is None or dt.version() != self._version:
                self._table = dt.to_pyarrow_table(engine="datafusion")
                self._version = dt.version()
            return self._table

    def _con(self) -> duckdb.DuckDBPyConnection:
        con = duckdb.connect()
        con.register("incidents", self.table())
        return con

    # -- lookups -----------------------------------------------------------------------------------
    def get_incident(self, incident_id: str) -> dict[str, Any] | None:
        con = self._con()
        rows = con.sql(
            "SELECT * EXCLUDE (record_ts, ingested_at) FROM incidents WHERE upper(incident_id) = upper(?)",
            params=[incident_id.strip()],
        ).to_arrow_table().to_pylist()
        if not rows:
            return None
        return {k: _jsonable(v) for k, v in rows[0].items() if v is not None}

    def count(self) -> int:
        return self.table().num_rows if self.exists() else 0

    # -- aggregates --------------------------------------------------------------------------------
    def stats(
        self,
        group_by: str | None = None,
        *,
        ci: str | None = None,
        priority: str | None = None,
        state: str | None = None,
        category: str | None = None,
        assignment_group: str | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        open_only: bool = False,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        if group_by is not None and group_by not in GROUP_BY_COLUMNS:
            raise ValueError(f"group_by must be one of {sorted(GROUP_BY_COLUMNS)}")

        where, params = _filters_sql(ci, priority, state, category, assignment_group, date_from, date_to)
        if open_only:
            where.append(f"coalesce(state, '') NOT IN {CLOSED_STATES}")
        where_sql = ("WHERE " + " AND ".join(where)) if where else ""

        closed_list = ", ".join(f"'{s}'" for s in CLOSED_STATES)
        hours = "date_diff('minute', opened_at, coalesce(resolved_at, closed_at)) / 60.0"
        select_metrics = f"""
            count(*) AS incidents,
            count(*) FILTER (WHERE coalesce(state, '') NOT IN ({closed_list})) AS open,
            count(*) FILTER (WHERE state IN ({closed_list})) AS resolved_or_closed,
            avg({hours}) AS mean_hours_to_resolve,
            median({hours}) AS median_hours_to_resolve,
            min(opened_at) AS first_opened,
            max(opened_at) AS last_opened
        """
        if group_by:
            expr = GROUP_BY_COLUMNS[group_by]
            sql = f"""
                SELECT {expr} AS {group_by}, {select_metrics}
                FROM incidents {where_sql}
                GROUP BY 1 ORDER BY incidents DESC, 1 LIMIT {int(limit)}
            """
        else:
            sql = f"SELECT {select_metrics} FROM incidents {where_sql}"
        rows = self._con().sql(sql, params=params).to_arrow_table().to_pylist()
        return [{k: _jsonable(v) for k, v in r.items()} for r in rows]

    # -- metadata ----------------------------------------------------------------------------------
    def distinct_values(self, column: str, limit: int = 30) -> list[str]:
        if column not in GROUP_BY_COLUMNS or column == "opened_month":
            raise ValueError(column)
        rows = self._con().execute(
            f"SELECT {column} AS v, count(*) AS n FROM incidents WHERE {column} IS NOT NULL GROUP BY 1 ORDER BY n DESC LIMIT {int(limit)}"
        ).fetchall()
        return [r[0] for r in rows]


def _filters_sql(ci, priority, state, category, assignment_group, date_from, date_to) -> tuple[list[str], list[Any]]:
    where: list[str] = []
    params: list[Any] = []
    if ci:
        where.append("(cmdb_ci ILIKE ? OR business_service ILIKE ?)")
        params += [f"%{ci}%", f"%{ci}%"]
    if priority:
        where.append("upper(priority) = upper(?)")
        params.append(priority if priority.upper().startswith("P") else f"P{priority}")
    if state:
        where.append("lower(state) = lower(?)")
        params.append(state)
    if category:
        where.append("category ILIKE ?")
        params.append(f"%{category}%")
    if assignment_group:
        where.append("assignment_group ILIKE ?")
        params.append(f"%{assignment_group}%")
    if date_from:
        where.append("opened_at >= CAST(? AS TIMESTAMPTZ)")
        params.append(date_from)
    if date_to:
        where.append("opened_at < CAST(? AS TIMESTAMPTZ) + INTERVAL 1 DAY")
        params.append(date_to)
    return where, params


def row_count(path: str) -> int:
    """Rows in a Delta table, from its metadata. 0 if the table does not exist."""
    return DeltaTable(path).count() if DeltaTable.is_deltatable(path) else 0


def table_history(path: str, limit: int = 20) -> list[dict[str, Any]]:
    """Delta commit log, newest first: version, timestamp, operation and its metrics."""
    if not DeltaTable.is_deltatable(path):
        return []
    out = []
    for h in DeltaTable(path).history(limit):
        out.append(
            {
                "version": h.get("version"),
                "timestamp": datetime.fromtimestamp(h["timestamp"] / 1000).isoformat(timespec="seconds") if h.get("timestamp") else None,
                "operation": h.get("operation"),
                "metrics": {k: v for k, v in (h.get("operationMetrics") or {}).items() if k.startswith("num_")},
            }
        )
    return out
