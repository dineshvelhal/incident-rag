# 2. Architecture

## System context

```mermaid
flowchart LR
    user([Engineer]) -- questions --> ui[Incident Analyst<br/>Streamlit app]
    user -- exports CSV --> sn[(ServiceNow<br/>instance)]
    sn -. CSV file .-> ui
    ui -- Messages API<br/>HTTPS --> claude[Claude API<br/>claude-opus-5-5]
    ui -- first run only --> hf[Hugging Face Hub<br/>embedding model download]
```

The only outbound calls are to the Claude API (each question) and to Hugging Face (a one-time
download of the embedding model). Incident data stays on local disk. The incident text that the
agent's tools return *is* sent to Claude as part of the conversation.

## Component view

```mermaid
flowchart TB
    subgraph Ingestion["Ingestion (incident_rag.sources / incident_rag.lake)"]
        conv[servicenow_csv.py<br/>convert_csv]
        ing[ingest.py<br/>ingest]
        idx[index.py<br/>build_index]
        doc[document.py<br/>build_document, content_hash]
        emb[rag/embeddings.py<br/>LocalEmbeddings]
    end
    subgraph Storage["Storage (data/)"]
        landing[/"landing/*.csv"/]
        bronze[(raw/*.parquet<br/>bronze)]
        silver[(delta/incidents<br/>silver)]
        gold[(delta/incident_chunks<br/>gold)]
    end
    subgraph Query["Query (incident_rag.rag / incident_rag.lake.store)"]
        store[store.py<br/>IncidentStore<br/>DuckDB over Arrow]
        search[retriever.py<br/>IncidentSearch<br/>numpy + BM25 + RRF]
    end
    subgraph Agent["Agent (incident_rag.agent)"]
        tools[tools.py<br/>4 tools]
        agentGraph[graph.py<br/>create_agent + ChatAnthropic<br/>+ InMemorySaver]
    end
    subgraph Interfaces
        cli[cli.py<br/>incident-rag]
        st[app/<br/>Streamlit pages]
        pipe[pipeline.py<br/>run_pipeline]
    end

    landing --> conv --> bronze --> ing --> silver --> idx --> gold
    doc --> idx
    emb --> idx
    silver --> store
    gold --> search
    emb --> search
    store --> tools
    search --> tools
    tools --> agentGraph
    agentGraph --> st
    agentGraph --> cli
    pipe --> conv & ing & idx
    st --> pipe
    cli --> pipe
```

## Medallion layers

"Medallion" is a common lakehouse pattern: data moves through three layers, and each layer is
cleaner and closer to how it will be used than the one before. Each layer answers a different
question:

| Layer | The question it answers | In this project |
|---|---|---|
| **Bronze** | "What exactly did we receive, and when?" | Every ServiceNow export, converted to typed Parquet and never changed afterwards. If the same incident appears in three exports, bronze has three rows for it. |
| **Silver** | "What is the current state of each incident?" | One clean row per incident: bronze files merged, duplicates removed, and the newest version (by `sys_updated_on`) kept. Use this for exact lookups and statistics. |
| **Gold** | "What is ready for the app to use?" | Data shaped for one job, which here is retrieval: each incident rendered as text, split into chunks and embedded as vectors. Use this for similarity and keyword search. |

Why three layers, and not one table:

- **Bronze makes everything replayable.** Silver and gold are derived data. If a normalisation
  rule or the merge logic changes, delete them and rebuild from bronze, with no need to export
  from ServiceNow again.
- **Silver separates "what is true" from "what was sent".** Exports overlap and arrive out of
  order. Silver settles that once, so every consumer sees the same single current version of each
  incident.
- **Gold keeps expensive, use-specific work out of silver.** Embedding is slow and depends on the
  model. Keeping it in its own table means silver stays a plain incident table, and gold can be
  rebuilt (for example after a model change) without touching silver.

### One incident through the layers

Say `INC0010003` is in Monday's export as *In Progress* and in Tuesday's export as *Closed*,
with resolution notes:

1. **Bronze:** two Parquet files, each with one row for `INC0010003`: the Monday row (In
   Progress) and the Tuesday row (Closed).
2. **Silver:** one row for `INC0010003`, the Closed version, because its `sys_updated_on` is
   newer. Running ingest again on Monday's file changes nothing.
3. **Gold:** one or more chunks such as `INC0010003#0`. Each holds the rendered text (header,
   summary, description, resolution notes, work notes) and a 384-dimension vector. When the
   incident changes in silver, its text hash changes, so its chunks are re-embedded on the next
   `index`.

The agent uses both of the last two layers. Its search tools find candidate incidents in
**gold**, and its lookup and statistics tools read exact fields from **silver**.

### Layer reference

| Layer | Location | Format | Grain | Written by | Purpose |
|---|---|---|---|---|---|
| Landing | `data/landing/*.csv` | ServiceNow CSV | one file per export | user / Streamlit upload | Hand-off point. Files move to `landing/processed/` after conversion. |
| Bronze | `data/raw/incidents_<ts>_<name>.parquet` | Parquet | one row per incident **per export** | `convert` | Immutable, typed copy of every export. Replayable. |
| Silver | `data/delta/incidents` | Delta | one row per incident (latest) | `ingest` (MERGE) | Source of truth for lookups and statistics. |
| Gold | `data/delta/incident_chunks` | Delta | one row per chunk | `index` (delete + append) | Retrieval: chunk text, filter metadata, embedding vector. |

Schemas are in [03 Data model](03-data-model.md).

## Technology stack

| Concern | Choice | Why |
|---|---|---|
| Table format | **Delta Lake** via `deltalake` (delta-rs) 1.x | ACID MERGE, versioning and time travel without Spark or a JVM. Works natively on Windows. |
| Columnar I/O | `pyarrow` | Lingua franca between Parquet, Delta, DuckDB and pandas. |
| CSV parsing | `pandas` | Robust quoted multi-line fields, BOM and encoding fallback. |
| Analytics | `duckdb` | SQL aggregates (counts, median time-to-resolve) over Arrow, zero-copy. |
| Embeddings | `sentence-transformers` `all-MiniLM-L6-v2` | Free, local, 384-dim, fast on CPU. |
| Keyword search | `rank-bm25` | Exact-token matches (CI names, error codes) that embeddings miss. |
| Chunking | `langchain-text-splitters` | Standard recursive splitter. |
| LLM | Claude `claude-opus-5-5` via `langchain-anthropic` | Strong tool use and grounded summarisation. |
| Agent runtime | LangChain 1.x `create_agent` (built on LangGraph) | Tool-calling loop, streaming and checkpointed memory out of the box. |
| UI | Streamlit | Multi-page app: chat with live streaming, file upload, table history, settings. |
| Config | `pydantic-settings` + `.env` | Typed settings with environment overrides. |

## Runtime view

Everything runs in **one Python process**: the Streamlit server, or one CLI invocation.

- **Streamlit** caches one `AgentBundle` (agent graph, `IncidentStore`, `IncidentSearch`, embedding model) with `st.cache_resource`. Every browser session shares it. Each session has its own `thread_id`, so conversations stay separate.
- **Freshness without restarts.** `IncidentStore` and `IncidentSearch` cache their in-memory copies keyed by **Delta table version**. After an upload and re-index, the next query sees a new version and reloads automatically.
- **Concurrency.** Reloads are guarded by a lock. Writes (the pipeline) are expected from one place at a time. Delta's optimistic concurrency would reject a conflicting concurrent commit rather than corrupt the table.

## Folder layout

```
parquet_delta_lake_rag/
├─ app/
│  ├─ streamlit_app.py           Entry point: page setup, sidebar, runs the selected page
│  ├─ app_pages/menu.py          The only place pages are registered
│  ├─ app_pages/<section>/       One script per page: home, assistant, data, settings
│  ├─ lib/                       backend, chat_lib, st_lib, icons, settings
│  ├─ images/                    Logos
│  └─ .streamlit/config.toml     Theme
├─ config/column_map.yaml        ServiceNow header aliases → canonical fields
├─ src/incident_rag/
│  ├─ config.py                  Settings (env prefix INCIDENT_RAG_), loads .env
│  ├─ cli.py                     `incident-rag` command
│  ├─ pipeline.py                run_pipeline(): convert → ingest → index
│  ├─ sources/servicenow_csv.py  CSV → bronze Parquet
│  ├─ lake/schema.py             Arrow schemas for bronze/silver/gold
│  ├─ lake/ingest.py             bronze → silver MERGE
│  ├─ lake/document.py           incident row → document text + hash
│  ├─ lake/index.py              silver → gold (incremental embed)
│  ├─ lake/store.py              silver reads: get, stats, history
│  ├─ rag/embeddings.py          LocalEmbeddings (LangChain Embeddings)
│  ├─ rag/retriever.py           IncidentSearch + HybridDeltaRetriever
│  └─ agent/{tools,prompts,graph}.py
├─ tests/                        pytest suite + fixtures/sn_incidents_sample.csv
├─ docs/                         this documentation
└─ data/                         created at runtime (git-ignored)
   ├─ landing/ (+ processed/)
   ├─ raw/
   └─ delta/{incidents,incident_chunks}/
```
