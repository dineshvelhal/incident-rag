"""Bronze Parquet -> silver Delta table (upsert on incident_id)."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
from deltalake import DeltaTable, write_deltalake

from incident_rag.config import Settings
from incident_rag.lake.schema import BRONZE_SCHEMA, SILVER_SCHEMA

log = logging.getLogger(__name__)


@dataclass
class IngestResult:
    files: int
    source_rows: int
    inserted: int
    updated: int
    version: int | None


def read_bronze(settings: Settings) -> pa.Table | None:
    files = sorted(settings.bronze_dir.glob("*.parquet"))
    if not files:
        return None
    tables = [pq.read_table(f).cast(BRONZE_SCHEMA) for f in files]
    return pa.concat_tables(tables)


def latest_per_incident(bronze: pa.Table) -> pa.Table:
    """One row per incident: the copy with the newest record_ts (sys_updated_on, else export time)."""
    df = bronze.to_pandas()
    df["record_ts"] = df["sys_updated_on"].fillna(df["exported_at"])
    df = df.sort_values(["record_ts", "exported_at"], kind="stable").drop_duplicates("incident_id", keep="last")
    df["ingested_at"] = pd.Timestamp(datetime.now(timezone.utc))
    df["ingested_at"] = df["ingested_at"].astype("datetime64[us, UTC]")
    return pa.Table.from_pandas(df[SILVER_SCHEMA.names], schema=SILVER_SCHEMA, preserve_index=False)


def ingest(settings: Settings) -> IngestResult:
    """Merge every bronze file into the silver table.

    Re-running is safe: a row is only overwritten when the incoming copy is newer
    (record_ts strictly greater), so replaying old exports changes nothing.
    """
    bronze = read_bronze(settings)
    if bronze is None:
        log.info("No bronze files in %s", settings.bronze_dir)
        return IngestResult(0, 0, 0, 0, current_version(settings))

    n_files = len(set(bronze.column("source_file").to_pylist()))
    source = latest_per_incident(bronze)
    path = str(settings.silver_path)
    settings.silver_path.parent.mkdir(parents=True, exist_ok=True)

    if not DeltaTable.is_deltatable(path):
        write_deltalake(path, source, mode="error", name="incidents", description="ServiceNow incidents (silver)")
        return IngestResult(n_files, source.num_rows, source.num_rows, 0, DeltaTable(path).version())

    dt = DeltaTable(path)
    metrics = (
        dt.merge(source=source, predicate="t.incident_id = s.incident_id", source_alias="s", target_alias="t")
        .when_matched_update_all(predicate="s.record_ts > t.record_ts")
        .when_not_matched_insert_all()
        .execute()
    )
    return IngestResult(
        files=n_files,
        source_rows=source.num_rows,
        inserted=int(metrics.get("num_target_rows_inserted", 0)),
        updated=int(metrics.get("num_target_rows_updated", 0)),
        version=DeltaTable(path).version(),
    )


def current_version(settings: Settings) -> int | None:
    path = str(settings.silver_path)
    return DeltaTable(path).version() if DeltaTable.is_deltatable(path) else None
