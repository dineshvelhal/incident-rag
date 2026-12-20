"""Cards that show the LLM and RAG settings, used on more than one page. Values are read-only; they come from `.env`."""
import streamlit as st

from incident_rag.config import PROJECT_ROOT, get_settings


def _card(title: str, rows: dict[str, str], help: str) -> None:
    with st.container(border=True, height="stretch"):
        st.markdown(f"**{title}**", help=help)
        st.table(rows, border="horizontal", alt=title)


def _on_off(value: bool) -> str:
    return "`on`" if value else "`off`"


def llm_card() -> None:
    s = get_settings()
    _card(
        "Language model",
        {
            "Model": f"`{s.llm_model}`",
            "Effort": f"`{s.effort}`",
            "Longest answer": f"`{s.max_tokens:,}` tokens",
            "Fallback model": _on_off(s.enable_fallbacks),
        },
        "Effort sets how much the model thinks: low, medium, high, xhigh or max. Higher is slower and costs more. "
        "The longest answer includes that thinking. With fallback on, another model answers when this one declines a question.\n\n"
        "In .env: `INCIDENT_RAG_LLM_MODEL`, `_EFFORT`, `_MAX_TOKENS`, `_ENABLE_FALLBACKS`",
    )


def index_build_card() -> None:
    s = get_settings()
    _card(
        "How the index is built",
        {
            "Embedding model": f"`{s.embedding_model.split('/')[-1]}`",
            "Chunk size": f"`{s.chunk_size:,}` characters",
            "Chunk overlap": f"`{s.chunk_overlap:,}` characters",
        },
        "After changing the chunk size or overlap, restart the app and use Rebuild index on the Load data page: "
        "chunks made earlier keep the old values until then.\n\n"
        "In .env: `INCIDENT_RAG_EMBEDDING_MODEL`, `_CHUNK_SIZE`, `_CHUNK_OVERLAP`",
    )


def index_search_card() -> None:
    s = get_settings()
    _card(
        "How it is searched",
        {
            "Incidents returned": f"`{s.default_k}` by default",
            "Candidates": f"`{s.candidate_pool}` per search",
            "Rank fusion (RRF)": f"`{s.rrf_k}`",
        },
        "The assistant can ask for more or fewer incidents. Candidates are the chunks taken from each search, by meaning and by keyword. "
        "Rank fusion merges the two lists; a lower constant favours the top results more.\n\n"
        "In .env: `INCIDENT_RAG_DEFAULT_K`, `_CANDIDATE_POOL`, `_RRF_K`",
    )


def knowledge_base_card() -> None:
    s = get_settings()
    folder = s.data_dir.relative_to(PROJECT_ROOT).as_posix() if s.data_dir.is_relative_to(PROJECT_ROOT) else str(s.data_dir)
    _card(
        "Knowledge base",
        {
            "Opened before": f"`{s.kb_opened_before:%d %b %Y}`" if s.kb_opened_before else "no limit",
            "Resolved or Closed only": _on_off(s.kb_closed_only),
            "CSV time zone": f"`{s.source_timezone}`",
            "Data folder": f"`{folder}`",
        },
        "Incidents outside the limits are left out when data is loaded. The time zone is the one ServiceNow used for dates in CSV exports.\n\n"
        "In .env: `INCIDENT_RAG_KB_OPENED_BEFORE`, `_KB_CLOSED_ONLY`, `_SOURCE_TIMEZONE`, `_DATA_DIR`",
    )
