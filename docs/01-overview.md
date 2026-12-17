# 1. Overview

## Purpose

Operations teams repeatedly hit the same failures: a hung mail transport service, an exhausted
database connection pool, an expired certificate. The knowledge of how each one was fixed lives in
ServiceNow incident records, but finding it means guessing the right keywords in a list view.

This project turns that incident history into something you can **ask**:

- *Have we seen this before?* Semantic and keyword search over descriptions, work notes and resolutions.
- *What fixed it?* The agent reads the full records and summarises root cause and resolution steps, citing incident numbers.
- *How often, how long, who?* Counts, rankings and time-to-resolve, computed exactly over the incident table rather than estimated by the LLM.

## Scope

| In scope | Out of scope (for now) |
|---|---|
| ServiceNow incident CSV exports as the source | Live ServiceNow API sync (see roadmap in [08](08-operations.md#roadmap)) |
| Bronze Parquet, silver/gold Delta Lake tables on local disk | Cloud object storage, multi-user deployment |
| Local embeddings, hybrid retrieval | Problems, changes, KB articles (same pattern would apply) |
| LangGraph agent with 4 read-only tools | Writing back to ServiceNow |
| Streamlit chat UI and CLI | Authentication / access control in the UI |

## Users and example questions

| User | Typical questions |
|---|---|
| On-call / service desk engineer | "Users get 'pool error Timeout waiting for idle object' from SAP. Seen before? What fixed it?" |
| Resolver group lead | "Which CIs had the most incidents last quarter and how long did they take to resolve?" |
| Problem manager | "Find incidents similar to INC0010003. Is this a recurring problem?" |
| Anyone | "Show me INC0010007." |

## How it works, in one paragraph

A ServiceNow CSV export is dropped into `data/landing/`. The **convert** step maps its columns to
a canonical schema, normalises priority, state and dates, and writes a **bronze** Parquet file.
**Ingest** merges all bronze files into the **silver** Delta table, keeping one current row per
incident. **Index** renders each incident as a text document, splits it into chunks, embeds them
with a local sentence-transformers model, and stores chunks and vectors in the **gold** Delta
table. Only new or changed incidents are re-embedded. The **agent** (Claude via LangChain/LangGraph)
answers questions by calling tools that search gold (hybrid vector + BM25) and query silver
(lookups and aggregates via DuckDB).

## Glossary

| Term | Meaning |
|---|---|
| **Bronze / silver / gold** | Medallion layers: raw-but-typed export files → one clean row per incident → retrieval-ready chunks with embeddings. See [Medallion layers](02-architecture.md#medallion-layers). |
| **Delta Lake** | Open table format on Parquet that adds ACID transactions, versioning (time travel) and MERGE. Used here via `deltalake` (delta-rs, Rust), with no Spark. |
| **Chunk** | A slice of an incident's text (≤ ~1000 chars) that is embedded and retrieved. Most incidents are one chunk. |
| **Embedding** | A 384-dimension vector representing a chunk's meaning (`all-MiniLM-L6-v2`). |
| **BM25** | Classic keyword relevance scoring. It catches exact tokens such as CI names, error codes and hostnames. |
| **RRF** | Reciprocal Rank Fusion: combines the vector and BM25 rankings by summing `1 / (60 + rank)`. |
| **CI** | Configuration item (`cmdb_ci`), e.g. `EXCH-PROD-01`. |
| **Agent** | An LLM that decides which tools to call, reads their results and writes the answer. |
| **Tool** | A Python function the agent can call (search, get, similar, stats). |
| **Thread** | One conversation. The agent remembers earlier turns within a thread. |
| **Effort** | Claude's setting for how much reasoning to spend (`low` … `max`). |

## Limitations

- **Data size.** Retrieval loads the gold table into memory. This is ideal for tens to tens of thousands of incidents. See [ADR-002](05-design-decisions.md#adr-002-the-delta-table-is-the-vector-store) for the scale-out path.
- **Answer quality depends on the export.** Incidents with an empty description and resolution notes give the agent little to work with. Include those columns in the export.
- **Time zones.** ServiceNow exports dates without an offset, so `INCIDENT_RAG_SOURCE_TIMEZONE` must match the exporting user's zone.
- **Conversation memory is in-process** (`InMemorySaver`). It is lost when the app restarts.
- **No access control.** Anyone who can open the Streamlit page can query all loaded incidents.
