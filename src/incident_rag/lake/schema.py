"""Arrow schemas for the three medallion layers.

bronze  data/raw/*.parquet           one file per ServiceNow export, normalised but otherwise as exported
silver  data/delta/incidents         one row per incident (latest version), Delta table
gold    data/delta/incident_chunks   chunks + embeddings for retrieval, Delta table
"""

from __future__ import annotations

import pyarrow as pa

TS = pa.timestamp("us", tz="UTC")

# Columns that hold free text, in the order they appear in the embedded document.
TEXT_FIELDS = ["short_description", "description", "close_code", "close_notes", "work_notes", "comments"]

# Timestamp columns parsed from the export.
DATE_FIELDS = ["opened_at", "resolved_at", "closed_at", "sys_updated_on"]

BRONZE_SCHEMA = pa.schema(
    [
        pa.field("incident_id", pa.string(), nullable=False),
        pa.field("opened_at", TS),
        pa.field("resolved_at", TS),
        pa.field("closed_at", TS),
        pa.field("sys_updated_on", TS),
        pa.field("priority", pa.string()),  # P1..P5
        pa.field("priority_label", pa.string()),  # Critical, High, Moderate, Low, Planning
        pa.field("impact", pa.string()),  # High, Medium, Low
        pa.field("urgency", pa.string()),
        pa.field("state", pa.string()),  # New, In Progress, On Hold, Resolved, Closed, Canceled
        pa.field("category", pa.string()),
        pa.field("subcategory", pa.string()),
        pa.field("cmdb_ci", pa.string()),
        pa.field("business_service", pa.string()),
        pa.field("assignment_group", pa.string()),
        pa.field("assigned_to", pa.string()),
        pa.field("caller", pa.string()),
        pa.field("short_description", pa.string()),
        pa.field("description", pa.string()),
        pa.field("close_code", pa.string()),
        pa.field("close_notes", pa.string()),
        pa.field("work_notes", pa.string()),
        pa.field("comments", pa.string()),
        pa.field("source_file", pa.string()),
        pa.field("exported_at", TS),
    ]
)

SILVER_SCHEMA = pa.schema(
    list(BRONZE_SCHEMA)
    + [
        # sys_updated_on when the export has it, else exported_at. Decides which copy of a row wins.
        pa.field("record_ts", TS),
        pa.field("ingested_at", TS),
    ]
)

GOLD_SCHEMA = pa.schema(
    [
        pa.field("chunk_id", pa.string(), nullable=False),  # <incident_id>#<chunk_index>
        pa.field("incident_id", pa.string(), nullable=False),
        pa.field("chunk_index", pa.int32()),
        pa.field("chunk_text", pa.string()),
        pa.field("short_description", pa.string()),
        pa.field("cmdb_ci", pa.string()),
        pa.field("business_service", pa.string()),
        pa.field("priority", pa.string()),
        pa.field("state", pa.string()),
        pa.field("category", pa.string()),
        pa.field("assignment_group", pa.string()),
        pa.field("opened_at", TS),
        pa.field("content_hash", pa.string()),  # sha256 of the full incident document text
        pa.field("embedding_model", pa.string()),
        pa.field("embedding", pa.list_(pa.float32())),
    ]
)
