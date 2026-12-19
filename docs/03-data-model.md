# 3. Data model

Schemas are defined once in `src/incident_rag/lake/schema.py`. All timestamps are
`timestamp[us, tz=UTC]`.

## Bronze — `data/raw/*.parquet` (`BRONZE_SCHEMA`)

One file per CSV export, named `incidents_<export UTC yyyymmddThhmmss>_<csv stem>.parquet`. Within
a file, a repeated incident number keeps the last row.

| Column | Type | Source (ServiceNow) | Notes |
|---|---|---|---|
| `incident_id` | string, required | `number` | e.g. `INC0010001` |
| `opened_at` | timestamp | `opened_at` / Opened | |
| `resolved_at` | timestamp | `resolved_at` / Resolved | |
| `closed_at` | timestamp | `closed_at` / Closed | |
| `sys_updated_on` | timestamp | `sys_updated_on` / Updated | Decides which copy of an incident wins in silver. |
| `priority` | string | `priority` | normalised `P1`…`P5` |
| `priority_label` | string | `priority` | `Critical`, `High`, `Moderate`, `Low`, `Planning` |
| `impact`, `urgency` | string | `impact`, `urgency` | normalised `High` / `Medium` / `Low` |
| `state` | string | `state` / `incident_state` | normalised, see below |
| `category`, `subcategory` | string | same | |
| `cmdb_ci` | string | `cmdb_ci` / Configuration item | |
| `business_service` | string | `business_service` / Service | |
| `assignment_group`, `assigned_to` | string | same | |
| `caller` | string | `caller_id` / Caller | |
| `short_description` | string, required | same | |
| `description` | string | same | multi-line text preserved |
| `close_code` | string | `close_code` / Resolution code | |
| `close_notes` | string | `close_notes` / Resolution notes | |
| `work_notes` | string | `work_notes` / `comments_and_work_notes` | |
| `comments` | string | `comments` / Additional comments | |
| `source_file` | string | — | CSV file name |
| `exported_at` | timestamp | — | CSV file modification time (UTC) |

## Silver — `data/delta/incidents` (`SILVER_SCHEMA`)

All bronze columns, plus:

| Column | Type | Meaning |
|---|---|---|
| `record_ts` | timestamp | `coalesce(sys_updated_on, exported_at)`, the version of this row |
| `ingested_at` | timestamp | when this row was last written by `ingest` |

**Limits:** with `INCIDENT_RAG_KB_OPENED_BEFORE` or `INCIDENT_RAG_KB_CLOSED_ONLY` set, `ingest` keeps incidents that break
them out of silver, and so out of gold. Both are off by default.

**Key:** `incident_id` (unique). **Not partitioned**: see [ADR-011](05-design-decisions.md#adr-011-no-partitioning).

## Gold — `data/delta/incident_chunks` (`GOLD_SCHEMA`)

| Column | Type | Meaning |
|---|---|---|
| `chunk_id` | string, unique | `<incident_id>#<chunk_index>` |
| `incident_id` | string | parent incident |
| `chunk_index` | int32 | 0-based position within the incident |
| `chunk_text` | string | the text that was embedded. Chunks after the first repeat the header line. |
| `short_description`, `cmdb_ci`, `business_service`, `priority`, `state`, `category`, `assignment_group`, `opened_at` | — | copied from silver, so search can filter and display without a join |
| `content_hash` | string | SHA-256 of the incident's **full** document text |
| `embedding_model` | string | model that produced the vector |
| `embedding` | list<float32> | L2-normalised vector (384 dims for MiniLM) |

### Document text

`lake/document.py::build_document` renders each incident like this:

```
[INC0010003 | P2 | Closed | ORA-ERP-DB | SAP ERP | Database | DB2 | Database Admins]
Summary: SAP transactions very slow - database connection pool exhausted
Description: SAP users report MIGO and VA01 taking more than 60 seconds. ...
Resolution code: Solved (Work Around)
Resolution notes: Connection pool max (50) exhausted by a runaway batch job ...
Work notes: Pool at 50/50 active. ...
```

The bracketed header puts the incident number, CI, priority and group into the text, so BM25
matches on them and every chunk the LLM sees is self-identifying.

## ServiceNow column mapping

`config/column_map.yaml` lists, per canonical field, the headers it accepts. Matching ignores
case, spaces, `.`, `_` and `-`, so `Short description`, `short_description` and
`SHORT-DESCRIPTION` are the same. When an export has two candidate columns (for example `state`
and `incident_state`), the alias listed first wins. The other column is reported as ignored.

Required: `incident_id` (`number`) and `short_description`. The converter fails with a clear
message if either is missing. Missing optional fields become null and are listed in the
pipeline output (`not in export: …`).

## Normalisation rules (`sources/servicenow_csv.py`)

| Field | Input examples | Stored as |
|---|---|---|
| priority | `1 - Critical`, `1`, `P1`, `Critical` | `P1` + `priority_label=Critical` |
| impact / urgency | `1 - High`, `2`, `Low` | `High`, `Medium`, `Low` |
| state | `7`, `Closed`, `6 - Resolved`, `cancelled`, `in progress` | `New`, `In Progress`, `On Hold`, `Resolved`, `Closed`, `Canceled` (unknown values kept as-is) |
| dates | `2026-01-05 08:12:44`, `05-01-2026 08:12:44`, `01/05/2026 08:12:44 AM` | the first format that parses every value in the column is used. Values are localised to `INCIDENT_RAG_SOURCE_TIMEZONE`, then converted to UTC. |
| text | leading/trailing spaces, `\r\n` | trimmed, `\n` line endings, empty → null |

State codes follow ServiceNow defaults: 1 New, 2 In Progress, 3 On Hold, 6 Resolved, 7 Closed, 8 Canceled.

## Keys, versions and change detection

| Mechanism | Where | Effect |
|---|---|---|
| `incident_id` | silver MERGE key | one row per incident |
| `record_ts` | silver MERGE condition `s.record_ts > t.record_ts` | only newer data overwrites. Replaying old exports is a no-op. |
| `content_hash` + `embedding_model` | gold | an incident is re-embedded only if its document text or the model changed |
| Delta table version | both tables | each write is a numbered commit. Readers cache by version. `incident-rag history` lists them. |
