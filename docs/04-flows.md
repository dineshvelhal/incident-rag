# 4. Flows

## 4.1 Export → convert → ingest

```mermaid
sequenceDiagram
    actor U as User
    participant SN as ServiceNow
    participant L as data/landing
    participant C as convert_csv
    participant B as data/raw (bronze)
    participant I as ingest
    participant S as Delta: incidents (silver)

    U->>SN: Incident list → Export → CSV
    U->>L: save file (or upload in app)
    C->>L: read CSV (utf-8-sig, dtype=str)
    C->>C: map headers via column_map.yaml
    C->>C: normalise priority / state / dates → UTC
    C->>B: write incidents_<ts>_<name>.parquet
    C->>L: move CSV to landing/processed/
    I->>B: read all bronze files
    I->>I: record_ts = coalesce(sys_updated_on, exported_at)<br/>keep newest row per incident
    alt silver table does not exist
        I->>S: write_deltalake (version 0)
    else
        I->>S: MERGE ON incident_id<br/>UPDATE WHEN s.record_ts > t.record_ts<br/>INSERT WHEN NOT MATCHED
    end
```

Notes:

- Ingest re-reads **all** bronze files each time. That is cheap at this scale and makes silver fully rebuildable from bronze.
- A MERGE that changes nothing creates no new Delta version.
- `incident-rag dataset pull` fills the same landing folder from the ServiceNow REST API. The rest of the flow is the same. See [09 Incident dataset](09-incident-dataset.md).

## 4.2 Incremental indexing

```mermaid
sequenceDiagram
    participant S as Delta: incidents (silver)
    participant X as build_index
    participant E as LocalEmbeddings
    participant G as Delta: incident_chunks (gold)

    X->>S: read all incidents
    X->>X: build_document() + content_hash() per incident
    X->>G: read (incident_id, content_hash, embedding_model)
    X->>X: changed = hash or model differs<br/>removed = in gold but not in silver
    X->>X: split changed docs into chunks (1000 / 150)
    X->>E: embed_documents(chunks)
    E-->>X: normalised vectors
    X->>G: DELETE WHERE incident_id IN (changed ∪ removed)
    X->>G: APPEND new chunks
```

With `--full` (or **Rebuild index** in the app), gold is overwritten in one commit and every
incident is re-embedded. Use this after changing the embedding model or chunk settings.

## 4.3 Answering a question

```mermaid
sequenceDiagram
    actor U as User
    participant UI as Streamlit
    participant A as Agent (LangGraph)
    participant M as Claude (claude-opus-5-5)
    participant T as Tools
    participant R as IncidentSearch
    participant D as IncidentStore (DuckDB)

    U->>UI: "Outlook can't connect, seen before?"
    UI->>A: stream({messages:[user]}, thread_id)
    A->>A: load thread history (InMemorySaver)
    A->>M: system prompt + history + tool schemas
    M-->>A: tool_use: search_incidents(query="Outlook cannot connect Exchange")
    A->>T: run tool
    T->>R: search(query, filters, k)
    R->>R: cosine top-50 ∪ BM25 top-50 → RRF → best chunk per incident
    R-->>T: hits
    T-->>A: JSON results
    A->>M: tool_result
    M-->>A: tool_use: get_incident("INC0010002") (optional, may run in parallel)
    A->>T: run tool
    T->>D: SELECT … WHERE incident_id = ?
    D-->>T: full record
    T-->>A: JSON record
    A->>M: tool_result
    M-->>A: final answer (streamed tokens) citing INC numbers
    A-->>UI: message chunks + node updates
    UI-->>U: answer, reasoning summary, tool calls and sources
    A->>A: checkpoint thread state
```

The loop repeats as long as Claude asks for tools. `create_agent` stops when the model returns a
message with no tool calls.

## 4.4 Upload from the app

```mermaid
sequenceDiagram
    actor U as User
    participant UI as Load data page
    participant P as run_pipeline
    participant Q as Store / Search caches

    U->>UI: choose CSV, click Load
    UI->>UI: save file to data/landing/
    UI->>P: convert → ingest → index
    P-->>UI: summary lines (rows, ignored columns, versions)
    UI->>UI: clear uploader, rerun page
    UI->>Q: count() / index()
    Q->>Q: Delta version changed → reload Arrow table / matrix + BM25
```

No restart is needed. The cached store and search engine notice the new Delta versions.

## 4.5 Conversation memory

```mermaid
flowchart LR
    s1[Browser session] -->|thread_id = uuid4| cp[(InMemorySaver)]
    cp -->|full message list incl. tool calls,<br/>tool results, thinking blocks| m[Next model call]
    btn[New conversation] -->|new uuid4| s1
```

- Each browser session gets its own `thread_id`. **New conversation** starts a fresh one.
- The full history is replayed to Claude each turn, unedited. This is required because Opus 5.5 checks that replayed thinking blocks belong to an unmodified conversation (see [06](06-agent-and-tools.md#claude-model-settings)).
- Opening another page while an answer is being written stops it. The conversation is kept, and the next question continues from the checkpoint before the stopped one, so the agent never sees a tool call without its result.
- Memory lives in process memory and is lost on restart. [08 Roadmap](08-operations.md#roadmap) covers persistent checkpointers.

## 4.6 Resolving a ticket

```mermaid
flowchart LR
    T[New ticket] --> S[search<br/>15 most similar incidents<br/>of the same application]
    S --> D{diagnose<br/>Claude: which known<br/>causes fit?}
    D -- none --> N[No precedent:<br/>no steps, closest incidents only]
    D -- one or more --> L[newer<br/>later incidents like<br/>the chosen ones]
    L --> W[write<br/>Claude: steps with citations]
    W --> C{check<br/>every step traced<br/>to a record?}
    C -- no, first time --> W
    C -- yes, or second time --> R[Resolution]
```

`agent/resolve.py` is a fixed LangGraph workflow, not the chat agent. Claude makes two decisions in it; code does the rest:

- **15 incidents, not 5.** With 5, a third of the test tickets with several possible causes miss one of them.
- **A separate step for newer fixes.** Search ranks by similarity, so incidents closed with an old workaround often come before the newer permanent fix.
- **The decision follows from the causes.** None is "no precedent", one is "known problem", more are "several possible causes" with a check that tells them apart.
- **The check is code.** Each step must cite incidents that were read, and versions, settings and larger numbers must appear in the records. Claude gets one chance to correct the answer. Anything still open is shown to the user.

The new ticket is never saved to the knowledge base.
