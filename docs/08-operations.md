# 8. Operations

## Routine refresh

1. Export incidents from ServiceNow (same columns each time; see the [README](../README.md#exporting-incidents-from-servicenow)).
2. Drop the CSV into `data/landing/` and run `incident-rag all`, or upload it on the **Load data** page and click **Load**.
3. Read the summary:
   ```
   convert  incidents_2026-12.csv: 64 incidents -> incidents_20261216T101500_incidents_2026-12.parquet
            not in export:   comments
   ingest   64 incidents from 3 file(s): 2 inserted, 5 updated (silver v4)
   index    7 of 66 incidents embedded (7 chunks), 0 removed (gold v8)
   ```
   - `ignored columns` lists headers that matched no field. Add an alias in `config/column_map.yaml` if one of them should be used.
   - `not in export` lists canonical fields the CSV lacked.
   - Only changed incidents are re-embedded.

Exports can overlap and arrive in any order: the newest `sys_updated_on` wins.

## Delta Lake housekeeping

Show history:

```powershell
incident-rag history
```

Time travel (read an older version):

```python
from deltalake import DeltaTable
old = DeltaTable("data/delta/incidents", version=2).to_pandas(engine="datafusion")
```

Compact small files and remove unreferenced files. Run this occasionally, for example after many refreshes:

```python
from deltalake import DeltaTable
for p in ("data/delta/incidents", "data/delta/incident_chunks"):
    dt = DeltaTable(p)
    dt.optimize.compact()
    dt.vacuum(retention_hours=168, dry_run=False)   # keeps 7 days of time travel
```

`vacuum` permanently deletes data files older than the retention period that are no longer
referenced. Versions older than that can no longer be time-travelled to.

## Reset and rebuild

| Goal | Action |
|---|---|
| Re-embed everything (new model or chunk settings) | `incident-rag index --full` or **Rebuild index** in the app |
| Rebuild silver and gold from bronze | stop the app, delete `data/delta/`, run `incident-rag ingest` then `incident-rag index` |
| Start over completely | stop the app, delete `data/`, re-export |

Bronze files in `data/raw/` are the replayable record of every export. Keep them unless you mean to forget that history.

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `required column(s) ['incident_id'] not found` | export headers not recognised | Check the headers printed in the error and add an alias in `config/column_map.yaml`. |
| Dates off by a few hours | export was in a local time zone | Set `INCIDENT_RAG_SOURCE_TIMEZONE`, delete `data/delta/` and bronze, re-export, run `all`. |
| `Unparseable dates set to null` warning | unusual date format | Add the format to `DATE_FORMATS` in `sources/servicenow_csv.py`. |
| Garbled characters | non-UTF-8 export | The converter falls back to Windows-1252 automatically. Otherwise re-export as UTF-8. |
| App says "Set ANTHROPIC_API_KEY" or answers with an authentication error | no credentials | Add the key to `.env` and restart Streamlit. |
| `400` mentioning `temperature`, `tool_choice` or thinking | a code change added a setting Opus 5.5 rejects | See [ADR-010](05-design-decisions.md#adr-010-claude-opus-55-request-settings). |
| `429` rate limit | too many requests | The SDK retries automatically. Lower `INCIDENT_RAG_EFFORT` or wait. |
| First run is slow or offline errors | embedding model downloading from Hugging Face | Let it finish once. The model is then cached under `%USERPROFILE%\.cache\huggingface`. |
| "To support symlinks on Windows…" message | Hugging Face cache notice | Harmless. Enable Windows Developer Mode to silence it. |
| Search returns unrelated incidents | nothing truly similar exists | Check `cosine_similarity`: below about 0.3 means a weak match. The agent is told to say so. |

## Cost notes

- Embeddings and search are local and free.
- Each question costs Claude tokens: system prompt + conversation history + tool results (about 1–5k tokens per search result set) + the answer. At the default `medium` effort, a typical question with 1–3 tool calls costs a few cents on `claude-opus-5-5` ($4 / $20 per million input/output tokens).
- Resolving one ticket costs about 4 to 12 cents and takes about 20 seconds.
- Long conversations resend their history each turn. Start a **New conversation** when switching topics.

## Security and data handling

- **Resolve a ticket** lists the open incidents and reads the chosen one with the ServiceNow login in `.env`. It never writes to ServiceNow. The login needs read access to incidents and to configuration items; without the second, the search is not limited to the ticket's application.
- Incident text returned by tools is sent to the Claude API. Don't load data that must not leave the network.
- `.env` holds the API key and, if used, the ServiceNow password. It is git-ignored. Never commit it.
- Tools are read-only. `incident_stats` cannot run arbitrary SQL.
- The Streamlit app has no authentication. Run it on localhost or behind an authenticating proxy.

## Roadmap

| Item | Notes |
|---|---|
| ServiceNow Table API connector | the REST client exists (`servicenow/`) but pulls only the [test dataset](09-incident-dataset.md). Still open: scheduled pull of incidents updated since the last `sys_updated_on`, producing bronze directly |
| Persistent conversations | `SqliteSaver` / Postgres checkpointer |
| More record types | problems, changes, KB articles, using the same medallion pattern with a `record_type` column |
| Re-ranking | cross-encoder over the top 20 fused hits once data grows |
| Scale-out search | ANN index (LanceDB / FAISS) behind `IncidentSearch` at around 1M chunks |
| Evaluation set | search is measured by `incident-rag dataset baseline`. the resolution workflow by `incident-rag dataset evaluate`. Still open: scoring the chat assistant |
| Access control | SSO in front of the app. Filter by assignment group per user. |
