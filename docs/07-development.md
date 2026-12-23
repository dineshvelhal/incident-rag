# 7. Development

## Setup

Requirements: Python 3.11+ (developed on 3.12, Windows 11). No Java needed.

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
copy .env.example .env
```

Put your Claude API key in `.env` as `ANTHROPIC_API_KEY=...`. Get one from the Claude Console
(platform.claude.com → API keys). Everything except the agent's LLM call (convert, ingest, index,
search, tests) works without a key.

## Configuration

`src/incident_rag/config.py` defines `Settings` (pydantic-settings). Every field can be set in
`.env` or the environment with the `INCIDENT_RAG_` prefix. Environment variables override `.env`.

| Variable | Default | Purpose |
|---|---|---|
| `ANTHROPIC_API_KEY` | — | Claude credentials (standard name, no prefix) |
| `INCIDENT_RAG_LLM_MODEL` | `claude-opus-5-5` | agent model |
| `INCIDENT_RAG_EFFORT` | `medium` | `low` / `medium` / `high` / `xhigh` / `max` |
| `INCIDENT_RAG_MAX_TOKENS` | `64000` | per response |
| `INCIDENT_RAG_ENABLE_FALLBACKS` | `true` | server-side refusal fallback |
| `INCIDENT_RAG_DATA_DIR` | `./data` | root of landing / raw / delta; a relative path starts at the project folder |
| `INCIDENT_RAG_COLUMN_MAP_PATH` | `./config/column_map.yaml` | CSV header aliases |
| `INCIDENT_RAG_SOURCE_TIMEZONE` | `UTC` | zone of exported dates |
| `INCIDENT_RAG_KB_OPENED_BEFORE` | — | keep incidents opened on or after this date out of the knowledge base |
| `INCIDENT_RAG_KB_CLOSED_ONLY` | `false` | accept only Resolved and Closed incidents |
| `INCIDENT_RAG_SN_INSTANCE_URL`, `_SN_USERNAME`, `_SN_PASSWORD` | — | ServiceNow REST API, for `incident-rag dataset` only |
| `INCIDENT_RAG_EMBEDDING_MODEL` | `sentence-transformers/all-MiniLM-L6-v2` | embedding model |
| `INCIDENT_RAG_CHUNK_SIZE` / `_CHUNK_OVERLAP` | `1000` / `150` | splitter |
| `INCIDENT_RAG_DEFAULT_K`, `_CANDIDATE_POOL`, `_RRF_K` | `5`, `50`, `60` | retrieval |

## CLI reference

```
incident-rag convert [--keep]      CSV in data/landing → bronze Parquet (--keep leaves the CSV in place)
incident-rag ingest                bronze → silver Delta (MERGE)
incident-rag index [--full]        silver → gold (incremental; --full re-embeds all)
incident-rag all [--full] [--keep] all three
incident-rag search QUERY [-k N] [--ci X] [--priority P1] [--state S]
incident-rag ask QUESTION          one-shot agent call
incident-rag resolve NUMBER         resolution of a ServiceNow ticket; or --text "..." [--ci X]
incident-rag history [--limit N]   Delta commits of both tables
incident-rag dataset COMMAND       test dataset and ServiceNow load, see 09-incident-dataset.md
```

Run the UI with `streamlit run app/streamlit_app.py`.

## App pages

| Page | File in `app/app_pages/` | What it does |
|---|---|---|
| Home | `home/home_page.py` | what is loaded, links to the other pages |
| Ask the analyst | `assistant/chat_page.py` | chat with the agent, sample questions, new conversation |
| Resolve a ticket | `assistant/resolve_page.py` | choose an open ServiceNow ticket, see all its fields and get a step-by-step resolution |
| Test scores | `assistant/test_scores_page.py` | hidden from the menu, open it at `/test-scores`; scores the resolution workflow on the test tickets, in the background, and shows each result next to the expected answer |
| Load data | `data/load_data_page.py` | upload CSV exports, rebuild the search index |
| Table history | `data/table_history_page.py` | versions of the silver and gold tables, and the search index settings |
| LLM & RAG settings | `settings/llm_rag_settings_page.py` | model, search and knowledge base settings in use (read-only) |

The sidebar holds only the menu and the status indicators (`configure_sidebar` in `lib/st_lib.py`). It runs on
every rerun, so it reads table metadata only and never loads the embedding model.

The settings cards are in `lib/settings_view.py`. When you add an LLM or RAG setting to `config.py`, add it there too.

To add a page:

1. Create `app/app_pages/<section>/<name>_page.py`. Start it with `page_header(...)`; never call `st.set_page_config`.
2. Register it in `app/app_pages/menu.py`, with an icon from `lib/icons.py`.
3. Run `pytest tests/test_app.py`. It finds the page by itself and renders it; update the expected number of pages.

## Code map and conventions

- **Layers don't skip.** `sources` produces bronze, `lake` owns Delta reads and writes, `rag` owns embeddings and search, `agent` composes them. The UI and CLI only call `pipeline.run_pipeline`, `build_agent` and `table_history`.
- **Schemas live in one place** (`lake/schema.py`). Bronze/silver/gold writes always cast to them.
- **Dependency injection over globals.** `build_index`, `IncidentSearch` and `build_agent` take an `embedder`, and `build_tools` takes a store and search engine. Tests pass fakes.
- **Read Delta with `engine="datafusion"`.** The pyarrow engine is deprecated in deltalake 1.x.
- **DuckDB:** use `con.sql(query, params=[...]).to_arrow_table()`. Always bind values as params, and whitelist identifiers.
- **Tools return JSON strings and never raise** for expected problems (not found, no data).

## Tests

```powershell
pytest
```

| File | Covers |
|---|---|
| `tests/test_convert.py` | field-name and label headers, BOM, multi-line text, time-zone conversion, priority/state/level normalisation, missing required column |
| `tests/test_lake.py` | ingest idempotency, newer-wins / older-ignored MERGE, incremental indexing, re-embed on model change |
| `tests/test_retrieval_and_tools.py` | hybrid ranking, every filter, similar-incident search, LangChain retriever wrapper, all four tools, tools before any data exists |
| `tests/test_synth.py` | dataset catalogue, schedule, writer with a fake Claude client, validation, baseline |
| `tests/test_servicenow.py` | REST client, load, date repair, duplicates after a timeout, read-back, pull, unload, all against an in-memory instance |
| `tests/test_resolve.py` | resolution workflow with a scripted model, citation check, scoring, ticket lookup |
| `tests/test_kb_guard.py` | test tickets stay out of silver and gold |
| `tests/test_agent_config.py` | the Claude request payload (no temperature, effort, adaptive thinking, fallbacks), graph builds |

The suite is offline and needs no API key:
- `FakeEmbeddings` in `tests/conftest.py` is a hashed bag-of-words embedder, so similar texts stay similar without downloading a model.
- Each test gets a fresh `data_dir` under pytest's `tmp_path`.
- `tests/fixtures/sn_incidents_sample.csv` holds 10 incidents in ServiceNow export format (BOM, CRLF, quoted multi-line fields), with deliberate recurrences: Exchange transport hangs and SAP connection-pool exhaustion.

Not covered automatically: a live Claude call. Check it manually with `incident-rag ask` after setting a key.

## How to extend

### Add another data source (for example, the ServiceNow Table API)

Write a function that returns a `pyarrow.Table` matching `BRONZE_SCHEMA` and writes it to
`settings.bronze_dir`. You can reuse `normalise_frame()` from `sources/servicenow_csv.py` on a
DataFrame whose columns already carry canonical names. Ingest and index need no changes.

### Index more fields

Add the column to the schemas (bronze and silver, and gold if it should be filterable), add its
alias in `column_map.yaml`, and include it in `lake/document.py::build_document`. Changing the
document changes every hash, so the next `index` re-embeds everything automatically.

### Swap the vector search

Replace `ChunkIndex` / `IncidentSearch.search()` in `rag/retriever.py` with an ANN-backed
implementation that returns the same `Hit` objects. Tools and the agent are unaffected.

### Change the embedding model

Set `INCIDENT_RAG_EMBEDDING_MODEL` and run `incident-rag index`. The model change is detected
per vector and everything is re-embedded.

### Add a tool

See [06 › Adding a tool](06-agent-and-tools.md#adding-a-tool).

### Persistent conversations

Swap `InMemorySaver()` for `langgraph-checkpoint-sqlite`'s `SqliteSaver` in `build_agent()`.
Do not trim or rewrite stored message history (see [ADR-010](05-design-decisions.md#adr-010-claude-opus-55-request-settings)).
