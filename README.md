# Incident RAG — ServiceNow incidents on Parquet / Delta Lake, with a LangGraph agent

![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)
![License: MIT](https://img.shields.io/badge/license-MIT-green)
[![LinkedIn](https://img.shields.io/badge/LinkedIn-dineshvelhal-0A66C2?logo=linkedin&logoColor=white)](https://www.linkedin.com/in/dineshvelhal/)

> **Status:** demo / learning project. Tested end to end against a ServiceNow developer
> instance (67 incidents) on Windows 11 with Python 3.12.

Ask questions about your past IT incidents in plain language:

- *"Outlook can't connect for a whole office. Have we seen this before, and what fixed it?"*
- *"How many incidents are still open, by priority?"*
- *"Show INC0010003 and find incidents like it."*

Or give it a new ticket and get a step-by-step resolution, where every step cites the past incidents it comes from.
If the history holds no reliable fix, it says so.

Incidents exported from ServiceNow as CSV are converted to Parquet and stored in versioned
Delta Lake tables. They are chunked, embedded locally and searched with hybrid (vector + keyword)
retrieval. A LangGraph agent powered by Claude answers questions and cites incident numbers.
Everything runs on one machine, with no Spark, no Java and no vector database.

```mermaid
flowchart LR
    SN[ServiceNow<br/>CSV export] --> B[(Bronze<br/>Parquet)] --> S[(Silver<br/>Delta: incidents)] --> G[(Gold<br/>Delta: chunks + vectors)]
    G --> R[Hybrid retriever] --> A[LangGraph agent<br/>Claude + 4 tools] --> UI[Streamlit chat]
    S --> A
```

## Requirements

- Python 3.11 or later
- An [Anthropic API key](https://console.anthropic.com/) for the agent. Loading, indexing and
  `incident-rag search` work without one.
- About 2 GB of disk for the Python packages (PyTorch, sentence-transformers) and the embedding model
- No Java, Spark or vector database: Delta Lake is accessed through
  [delta-rs](https://delta-io.github.io/delta-rs/)

## Quick start

Windows (PowerShell):

```powershell
git clone https://github.com/dineshvelhal/incident-rag.git
cd incident-rag
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
copy .env.example .env      # then put your ANTHROPIC_API_KEY in .env
```

macOS / Linux:

```bash
git clone https://github.com/dineshvelhal/incident-rag.git
cd incident-rag
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env        # then put your ANTHROPIC_API_KEY in .env
```

To install the exact versions this project was tested with, use
`pip install -r requirements.txt` instead of `pip install -e ".[dev]"`.

Load data: export incidents from ServiceNow (see below) into `data/landing/`, or try the bundled
sample of 10 made-up incidents:

```powershell
mkdir data\landing -Force; copy tests\fixtures\sn_incidents_sample.csv data\landing\   # Windows
```

```bash
mkdir -p data/landing && cp tests/fixtures/sn_incidents_sample.csv data/landing/       # macOS / Linux
```

```bash
incident-rag all
```

Chat:

```bash
streamlit run app/streamlit_app.py
```

You can also upload CSV exports on the app's **Load data** page. The first run downloads the embedding model (about 90 MB).

> **Cost:** each question is a paid call to Claude Opus 5.5 with thinking enabled, and an agent
> turn usually makes several tool calls. Set `INCIDENT_RAG_EFFORT=low` in `.env` to spend less per
> question. See [cost notes](docs/08-operations.md#cost-notes).

> **Your data stays local:** `data/` (CSV exports, Parquet, Delta tables) and `.env` (your API key)
> are git-ignored, so they won't be committed if you fork this repo. Incident text is sent to the
> Anthropic API only as part of the agent's prompts. See
> [security and data handling](docs/08-operations.md#security-and-data-handling).

## Running the tests

```bash
pytest
```

The tests (99) use the bundled sample CSV, a temporary data folder and a fake embedder. They make no
API calls and don't need an API key.

## Exporting incidents from ServiceNow

1. Open **Incident → All**.
2. Personalise the list columns (gear icon) to include at least:
   - `Number`, `Opened`, `Resolved`, `Closed`, `Updated`
   - `Priority`, `Impact`, `Urgency`, `State`
   - `Category`, `Subcategory`, `Configuration item`, `Service`
   - `Assignment group`, `Assigned to`, `Caller`
   - `Short description`, `Description`, `Resolution code`, `Resolution notes`
   - `Work notes`, if your instance exports it
3. Right-click a column header → **Export → CSV**.
4. Put the file in `data/landing/` and run `incident-rag all`, or upload it in the app.

Field-name headers (`short_description`) and label headers (`Short description`) both work. Set
`INCIDENT_RAG_SOURCE_TIMEZONE` in `.env` to the time zone of the ServiceNow user who exported the
CSV, because exported dates carry no offset.

## CLI

| Command | What it does |
|---|---|
| `incident-rag all [--full] [--keep]` | convert → ingest → index |
| `incident-rag convert [--keep]` | CSV in `data/landing` → bronze Parquet |
| `incident-rag ingest` | bronze → silver Delta table (upsert) |
| `incident-rag index [--full]` | silver → gold chunks + embeddings (incremental) |
| `incident-rag search "query" [-k 5] [--ci X] [--priority P1] [--state New]` | hybrid search, no LLM |
| `incident-rag ask "question"` | one question to the agent |
| `incident-rag resolve INC0010001` | step-by-step resolution of a new ticket, read from ServiceNow (or `--text "..." [--ci X]`) |
| `incident-rag history` | Delta commit history of both tables |
| `incident-rag dataset ...` | build 500 test incidents, load them into ServiceNow over REST, pull the history back ([details](docs/09-incident-dataset.md)) |

## Documentation

| Doc | Contents |
|---|---|
| [01 Overview](docs/01-overview.md) | purpose, scope, example questions, glossary, limitations |
| [02 Architecture](docs/02-architecture.md) | components, layers, tech stack, runtime view, folder layout |
| [03 Data model](docs/03-data-model.md) | bronze/silver/gold schemas, ServiceNow mapping, normalisation rules |
| [04 Flows](docs/04-flows.md) | sequence diagrams for ingestion, indexing, question answering, upload |
| [05 Design decisions](docs/05-design-decisions.md) | ADRs: why each major choice was made |
| [06 Agent and tools](docs/06-agent-and-tools.md) | agent graph, prompt, tool contracts, retrieval tuning, Claude settings |
| [07 Development](docs/07-development.md) | setup, configuration, tests, conventions, how to extend |
| [08 Operations](docs/08-operations.md) | routine runs, Delta maintenance, troubleshooting, cost, roadmap |
| [09 Incident dataset](docs/09-incident-dataset.md) | the 400 historical and 100 test incidents, and how they are loaded |

## License

[MIT](LICENSE)
