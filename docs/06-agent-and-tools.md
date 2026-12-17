# 6. Agent and tools

## Agent graph

`agent/graph.py::build_agent` returns an `AgentBundle(agent, store, search)`. The agent is LangChain's
`create_agent`, a compiled LangGraph `StateGraph`:

```mermaid
flowchart LR
    start([START]) --> model[model<br/>ChatAnthropic]
    model -- tool calls --> tools[tools<br/>ToolNode: 4 tools]
    tools --> model
    model -- no tool calls --> fin([END])
    cp[(InMemorySaver<br/>per thread_id)] -.state.- model
```

Use it directly:

```python
from incident_rag.config import get_settings
from incident_rag.agent.graph import build_agent

bundle = build_agent(get_settings())
cfg = {"configurable": {"thread_id": "demo"}}
out = bundle.agent.invoke({"messages": [{"role": "user", "content": "Seen SAP pool exhaustion before?"}]}, cfg)
print(out["messages"][-1].text)
```

Or from the shell: `incident-rag ask "Seen SAP pool exhaustion before?"`.

## System prompt

`agent/prompts.py`. Summary of its rules:

- Use `search_incidents` for symptoms and "how was it fixed", `get_incident` for full detail, `find_similar_incidents` for recurrences, and `incident_stats` for any counting or timing question. **Never estimate counts from search results.**
- Cite incident numbers next to the facts they support. Give concrete resolution steps and root cause, and say whether the fix was permanent or a workaround.
- Say plainly when nothing relevant was found. Never invent incidents or numbers.
- The dataset is small, so don't over-generalise.
- Today's date is injected, so "last month" questions can be turned into date filters.

## Tool contracts

All tools return JSON text. Errors are returned as `{"error": "..."}` rather than raised, so the
model can recover (for example, retry with different filters).

### `search_incidents`

| Arg | Type | Default | Meaning |
|---|---|---|---|
| `query` | str | — | symptoms, error text, question |
| `ci` | str? | — | substring of `cmdb_ci` or `business_service` (case-insensitive) |
| `priority` | str? | — | `P1`…`P5` (or `1`…`5`) |
| `state` | str? | — | exact normalised state |
| `category`, `assignment_group` | str? | — | substring match |
| `date_from`, `date_to` | str? | — | ISO dates, inclusive, on `opened_at` |
| `k` | int | 5 | 1–15 incidents |

Returns `{"results": [{incident_id, relevance, cosine_similarity, short_description, priority, state, cmdb_ci, business_service, category, assignment_group, opened_at, text}]}`.
`text` is the best-matching chunk, cut at 1200 chars. An empty result includes a `note` suggesting a broader search.

### `get_incident`

| Arg | Type | Meaning |
|---|---|---|
| `incident_number` | str | e.g. `INC0010001` (case-insensitive) |

Returns every non-null silver column for that incident.

### `find_similar_incidents`

| Arg | Type | Default | Meaning |
|---|---|---|---|
| `incident_number` | str | — | reference incident |
| `k` | int | 5 | 1–15 |

Takes the mean of the reference incident's chunk embeddings and returns the nearest other
incidents (`{"incident": ..., "similar": [...]}`). Text is cut at 600 chars.

### `incident_stats`

| Arg | Type | Meaning |
|---|---|---|
| `group_by` | one of `priority, state, category, subcategory, cmdb_ci, business_service, assignment_group, assigned_to, close_code, opened_month` | omit for one overall row |
| `ci, priority, state, category, assignment_group, date_from, date_to` | as above | filters |
| `open_only` | bool | only states other than Resolved, Closed or Canceled |

Each row has `incidents, open, resolved_or_closed, mean_hours_to_resolve, median_hours_to_resolve, first_opened, last_opened`.
Hours to resolve = `coalesce(resolved_at, closed_at) − opened_at`. Results are capped at 50 groups.

## Retrieval tuning

| Setting (`INCIDENT_RAG_…`) | Default | Effect |
|---|---|---|
| `EMBEDDING_MODEL` | `sentence-transformers/all-MiniLM-L6-v2` | Any sentence-transformers model. Changing it triggers a full re-embed on the next `index`. |
| `CHUNK_SIZE` / `CHUNK_OVERLAP` | 1000 / 150 chars | Smaller chunks give more precise matches but less context per hit. Run `index --full` after changing. |
| `DEFAULT_K` | 5 | incidents returned when the model doesn't pass `k` |
| `CANDIDATE_POOL` | 50 | hits taken from each ranker before fusion |
| `RRF_K` | 60 | RRF constant. Lower values favour top-ranked items more strongly. |

Check retrieval without the LLM:
`incident-rag search "mail stuck in queue" --ci EXCH -k 5`. The output shows the fused score, cosine
similarity, and each hit's vector and keyword rank.

## Claude model settings

Configured in `agent/graph.py::build_llm` (rationale in [ADR-010](05-design-decisions.md#adr-010-claude-opus-55-request-settings)):

```python
ChatAnthropic(
    model="claude-opus-5-5",            # INCIDENT_RAG_LLM_MODEL
    max_tokens=64000,
    reasoning_effort="medium",          # → output_config.effort; INCIDENT_RAG_EFFORT
    thinking={"type": "adaptive", "display": "summarized"},
    betas=["server-side-fallback-2026-07-01"],
    model_kwargs={"fallbacks": "default"},   # INCIDENT_RAG_ENABLE_FALLBACKS=false to turn off
    streaming=True,
)
```

Effort guide:
- `low`: fastest and cheapest. Fine for lookups and single searches.
- `medium` (the default): good for multi-tool questions.
- `high`: for harder root-cause analysis across many incidents.

Do **not** add `temperature`, forced `tool_choice`, or message-trimming middleware. All three break requests on this model.

## Adding a tool

1. Add a function inside `build_tools()` in `agent/tools.py`, decorated with `@tool(parse_docstring=True)`. The docstring's first line is the description the model sees, and the `Args:` section documents each parameter.
2. Return JSON text, and return errors as `{"error": ...}`.
3. Add it to the returned list, mention when to use it in `prompts.py`, and add a test in `tests/test_retrieval_and_tools.py`.
