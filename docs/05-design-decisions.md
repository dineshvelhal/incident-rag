# 5. Design decisions

Architecture Decision Records. Each one gives the context, the decision, its consequences and the
alternatives that were considered.

---

## ADR-001: delta-rs instead of Spark

**Context.** The requirement is Parquet with Delta Lake. The machine has Python 3.12 and no Java. The data volume is small (tens to thousands of incidents).

**Decision.** Use the `deltalake` Python package (delta-rs, Rust) for all Delta reads and writes, including MERGE, DELETE and history.

**Consequences.**
- No JVM, no Spark session start-up, and the same code runs on a laptop and in CI.
- The tables are standard Delta. Spark, Databricks, DuckDB and Polars can read them later without migration.
- Fewer table features than Spark (for example, no Change Data Feed writer in this setup). None are needed here.

**Alternatives.**
- PySpark + delta-spark: needs Java and is heavyweight for this scale.
- Plain Parquet files: no ACID upsert, no versioning.

---

## ADR-002: The Delta table is the vector store

**Context.** RAG needs vector search. The data is small and must stay versioned alongside the incident data.

**Decision.** Store embeddings as a `list<float32>` column in the gold Delta table. At query time, load the table into a numpy matrix (cached by Delta version) and use brute-force cosine similarity.

**Consequences.**
- One storage system and one source of truth. Every re-index is a Delta commit you can inspect or time-travel.
- Exact (not approximate) nearest neighbours. At 10k chunks × 384 dims, a query takes about 1 ms.
- Memory grows linearly: roughly 1.5 KB per chunk for MiniLM. The `IncidentSearch.search()` contract is the swap point for an ANN index (LanceDB, FAISS, pgvector) if data grows into the millions.

**Alternatives.**
- Chroma / FAISS / LanceDB as a second store: extra moving part and sync logic.
- A Databricks / Azure AI Search vector index: requires cloud services the project doesn't otherwise need.

---

## ADR-003: Hybrid retrieval (vector + BM25) fused with RRF

**Context.** Incident text mixes natural language ("users can't send mail") with exact identifiers (`EXCH-PROD-01`, `ORA-12519`, `ZFI_RECON`). Embeddings capture the former and blur the latter.

**Decision.** Rank by cosine similarity and by BM25 separately (top 50 each, after metadata filters), merge them with Reciprocal Rank Fusion (`Σ 1/(60 + rank)`), and keep the best chunk per incident.

**Consequences.**
- Robust to both phrasing styles, with no score calibration needed between the two methods.
- The tokenizer keeps hyphenated and dotted tokens (`db-01.prod`), so identifiers survive.
- Each hit also carries its raw `cosine_similarity`, so the agent can judge weak matches.

**Alternatives.** Vector-only (misses identifiers). Weighted score blending (needs tuning per dataset). A cross-encoder re-ranker (more latency and a second model; worth adding if data grows).

---

## ADR-004: Local embeddings (`all-MiniLM-L6-v2`)

**Context.** Embeddings run over every incident and every query. Incident text may be sensitive.

**Decision.** Use sentence-transformers locally on CPU, behind LangChain's `Embeddings` interface.

**Consequences.** Free, offline after the first download, and incident text is not sent to an embedding API. 384 dims keeps gold small. The model name is stored per vector, so changing the model triggers a full re-embed automatically.

**Alternatives.** Hosted embedding APIs (cost, a key, and data leaves the machine). Larger local models such as `bge-base` (better recall, slower). Swap them via `INCIDENT_RAG_EMBEDDING_MODEL`.

---

## ADR-005: CSV export now, ServiceNow Table API later

**Status.** Extended by [ADR-012](#adr-012-rest-api-for-the-incident-dataset). CSV export is still supported.

**Context.** The source is a ServiceNow developer instance with 50–70 incidents. The user can export CSV today.

**Decision.** Build a CSV converter that tolerates header style, BOM, multi-line text and date formats, configured by `column_map.yaml`.

**Consequences.** No credentials or network access to ServiceNow are needed. Re-exports are a manual step. The converter's output (bronze schema) is the contract, so a future API connector only has to produce the same Arrow table.

**Alternatives.** Table API pull (`/api/now/table/incident`): automatable, but needs instance credentials and paging. It's on the roadmap.

---

## ADR-006: MERGE on `number`, gated by `sys_updated_on`

**Context.** Exports overlap. The same incident appears in many exports, in different states.

**Decision.** Silver keeps one row per `incident_id`. A row is replaced only when the incoming `record_ts` (`sys_updated_on`, else export time) is strictly newer.

**Consequences.** Re-running ingest, or loading exports out of order, never regresses an incident to an older state. If an export lacks `sys_updated_on`, export file time decides, so newer files win.

**Alternatives.** Append-only history in silver (more complex queries for "current state"). Bronze already keeps the full history of exports.

---

## ADR-007: Content-hash incremental indexing

**Context.** Embedding is the slowest pipeline step. Most incidents don't change between exports.

**Decision.** Hash each incident's rendered document. Re-embed only incidents whose hash or embedding model differs from gold. Delete their old chunks and append the new ones.

**Consequences.** Re-runs are fast and idempotent. Rendering changes (`build_document`) automatically re-embed whatever they affect. Deletions in silver propagate to gold.

**Alternatives.** Delta Change Data Feed (needs CDF enabled and doesn't catch rendering or model changes). Always re-embed everything (simple, but slow as data grows).

---

## ADR-008: Whitelisted stats tool instead of text-to-SQL

**Context.** Users ask "how many / which group / how long" questions. LLMs estimating counts from search results are wrong, and free-form SQL from an LLM is a correctness and safety risk.

**Decision.** `incident_stats` exposes a fixed set of group-by columns and filters. Values are bound as SQL parameters, and group-by names are mapped through a whitelist dict, never interpolated from model input.

**Consequences.** Exact numbers, no injection surface, predictable output shape. New analytical questions may need a new group-by or metric in `store.py`.

**Alternatives.** A text-to-SQL tool (flexible, but needs a read-only sandbox, validation and still risks wrong joins or filters).

---

## ADR-009: LangChain `create_agent` + `InMemorySaver`

**Context.** The requirement is LangGraph / LangChain agents.

**Decision.** Use LangChain 1.x `create_agent` (a prebuilt LangGraph graph: `model` ↔ `tools` loop) with an in-memory checkpointer keyed by `thread_id`.

**Consequences.** Streaming, parallel tool calls and per-thread memory with little code. It's a standard LangGraph graph, so middleware, interrupts (human-in-the-loop) or a persistent checkpointer (SQLite/Postgres) can be added without restructuring.

**Alternatives.** A hand-built `StateGraph` (more control, more code, not needed yet). Calling the Anthropic SDK directly (the requirement names LangChain/LangGraph).

---

## ADR-010: Claude Opus 5.5 request settings

**Context.** `claude-opus-5-5` has API rules that older LangChain examples break.

**Decision.** In `agent/graph.py::build_llm`:

| Setting | Value | Reason |
|---|---|---|
| `temperature` / `top_p` | not sent | rejected (400) on this model |
| `thinking` | `{"type": "adaptive", "display": "summarized"}` | thinking can't be disabled on Opus 5.5. A summary is shown in the UI. |
| `reasoning_effort` → `output_config.effort` | `medium` (configurable) | the API default for Opus 5.5 is `medium`. Set explicitly so it's visible and tunable. |
| `betas` + `fallbacks` | `server-side-fallback-2026-07-01`, `"default"` | if a request is declined by a safety classifier, the API retries on a fallback model instead of failing |
| `tool_choice` | left at `auto` | forced `any`/`tool` returns 400 on Opus 5.5 |
| history | never trimmed or edited | replayed thinking blocks must come from an unmodified conversation |
| `max_tokens` | 64000, streaming | room for long answers without HTTP timeouts |

**Consequences.** `with_structured_output()` must not use its default tool-forcing method. Use `method="json_schema"` if structured output is ever needed. `tests/test_agent_config.py` asserts these settings on the request payload.

---

## ADR-011: No partitioning

**Context.** Delta partitioning helps large tables by pruning files.

**Decision.** Neither silver nor gold is partitioned.

**Consequences.** At tens to thousands of rows, partitioning would only create many tiny files. Revisit at around 1M+ rows: partition silver by `opened_month`, or use Z-order on `cmdb_ci` with `optimize`.

---

## ADR-012: REST API for the incident dataset

**Context.** The 500 dataset incidents have to be created in ServiceNow, and only the 400 historical ones may come back into the knowledge base.

**Decision.** Use the Table API with basic auth. Pulled incidents are written as a CSV into the landing folder, so conversion, ingest and indexing stay as they are. The limit on what may enter the knowledge base is enforced in `ingest`, not in the pull.

**Consequences.** One set of normalisation rules serves both routes. A CSV upload cannot bring a test ticket in by accident. Credentials are now needed, but only for `incident-rag dataset`.

**Alternatives.** An import set with a transform map can switch business rules off, but needs set-up on the instance. It remains the fallback if an instance doesn't keep historical dates.
