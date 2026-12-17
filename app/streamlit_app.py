"""Streamlit chat UI for the incident analyst agent.

Run:  streamlit run app/streamlit_app.py
"""

from __future__ import annotations

import json
import os
import uuid
from typing import Any

import streamlit as st
from langchain_core.messages import AIMessage, AIMessageChunk, ToolMessage

from incident_rag.agent.graph import build_agent
from incident_rag.config import get_settings
from incident_rag.lake.store import table_history
from incident_rag.pipeline import run_pipeline
from incident_rag.rag.embeddings import get_embedder

st.set_page_config(page_title="Incident Analyst", page_icon=":material/troubleshoot:", layout="wide")

settings = get_settings()

SAMPLE_QUESTIONS = [
    "Email is down for a whole office. Have we seen this before and what fixed it?",
    "How many incidents are still open, by priority?",
    "Which configuration items have the most incidents, and how long do they take to resolve?",
    "Find incidents similar to the most recent P1.",
]


# --------------------------------------------------------------------------------------------------
# Cached resources
# --------------------------------------------------------------------------------------------------
@st.cache_resource(show_spinner="Loading embedding model...")
def get_bundle():
    return build_agent(settings, embedder=get_embedder(settings.embedding_model))


def has_credentials() -> bool:
    return bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"))


# --------------------------------------------------------------------------------------------------
# Session state
# --------------------------------------------------------------------------------------------------
if "thread_id" not in st.session_state:
    st.session_state.thread_id = str(uuid.uuid4())
    st.session_state.history = []  # [{"role", "content", "tools": [...], "thinking": str}]
st.session_state.setdefault("pending", None)
st.session_state.setdefault("uploader_key", 0)


def new_conversation() -> None:
    st.session_state.thread_id = str(uuid.uuid4())
    st.session_state.history = []


# --------------------------------------------------------------------------------------------------
# Sidebar: data pipeline and status
# --------------------------------------------------------------------------------------------------
bundle = get_bundle()

with st.sidebar:
    st.header("Incident data")

    if bundle.store.exists():
        silver_hist = table_history(str(settings.silver_path), 1)
        gold_hist = table_history(str(settings.gold_path), 1)
        c1, c2 = st.columns(2)
        c1.metric("Incidents", bundle.store.count(), help=f"Silver Delta table, version {silver_hist[0]['version'] if silver_hist else '-'}")
        try:
            c2.metric("Chunks indexed", len(bundle.search.index()), help=f"Gold Delta table, version {gold_hist[0]['version'] if gold_hist else '-'}")
        except FileNotFoundError:
            c2.metric("Chunks indexed", 0)
    else:
        st.info("No incidents loaded yet. Upload a ServiceNow incident CSV export below.")

    uploads = st.file_uploader(
        "Upload ServiceNow CSV export", type=["csv"], accept_multiple_files=True, key=f"uploader-{st.session_state.uploader_key}"
    )
    col_a, col_b = st.columns(2)
    load_clicked = col_a.button("Load", type="primary", disabled=not uploads, use_container_width=True)
    rebuild_clicked = col_b.button("Rebuild index", use_container_width=True, help="Re-embed every incident")

    if load_clicked or rebuild_clicked:
        settings.ensure_dirs()
        for f in uploads or []:
            (settings.landing_dir / f.name).write_bytes(f.getbuffer())
        with st.spinner("Converting, ingesting and indexing..."):
            try:
                result = run_pipeline(settings, bundle.search.embedder, full_reindex=rebuild_clicked)
                st.session_state.pipeline_log = result.summary_lines()
            except Exception as e:  # surface mapping errors etc. to the user
                st.session_state.pipeline_log = [f"error: {e}"]
        st.session_state.uploader_key += 1  # clear the uploader so a file is not loaded twice
        st.rerun()

    if st.session_state.get("pipeline_log"):
        st.code("\n".join(st.session_state.pipeline_log), language=None, wrap_lines=True)

    with st.expander("Delta table history"):
        for label, path in (("incidents (silver)", settings.silver_path), ("incident_chunks (gold)", settings.gold_path)):
            st.caption(label)
            hist = table_history(str(path), 10)
            if hist:
                st.dataframe(
                    [{"version": h["version"], "time": h["timestamp"], "operation": h["operation"], **h["metrics"]} for h in hist],
                    hide_index=True,
                    use_container_width=True,
                )
            else:
                st.write("—")

    st.divider()
    st.header("Conversation")
    st.button("New conversation", on_click=new_conversation, use_container_width=True)
    st.caption("Try:")
    for q in SAMPLE_QUESTIONS:
        if st.button(q, key=f"sample-{q}", use_container_width=True):
            st.session_state.pending = q
    st.divider()
    st.caption(f"Model `{settings.llm_model}` · effort `{settings.effort}` · embeddings `{settings.embedding_model.split('/')[-1]}`")


# --------------------------------------------------------------------------------------------------
# Rendering helpers
# --------------------------------------------------------------------------------------------------
def _blocks(content: Any) -> list[dict]:
    if isinstance(content, str):
        return [{"type": "text", "text": content}] if content else []
    return [b for b in content if isinstance(b, dict)]


def _fmt_args(args: dict) -> str:
    return ", ".join(f"{k}={json.dumps(v, ensure_ascii=False)}" for k, v in args.items() if v not in (None, "", False))


def _summarise_tool_result(name: str, content: str) -> tuple[str, list[dict]]:
    """One-line summary plus any incidents mentioned, for the sources panel."""
    try:
        data = json.loads(content)
    except (TypeError, json.JSONDecodeError):
        return "returned text", []
    if "error" in data:
        return f"error: {data['error']}", []
    if name == "search_incidents":
        res = data.get("results", [])
        return f"{len(res)} incident(s)", res
    if name == "find_similar_incidents":
        res = data.get("similar", [])
        return f"{len(res)} similar incident(s)", res
    if name == "get_incident":
        return f"{data.get('incident_id')}: {data.get('short_description', '')}", [data]
    if name == "incident_stats":
        return f"{len(data.get('rows', []))} row(s)", []
    return "done", []


def render_tools(tools: list[dict]) -> None:
    if not tools:
        return
    sources: dict[str, dict] = {}
    with st.expander(f"Tool calls ({len(tools)}) and sources", expanded=False):
        for t in tools:
            st.markdown(f"**`{t['name']}`**({_fmt_args(t['args'])}) → {t.get('summary', '…')}")
            for inc in t.get("incidents", []):
                sources.setdefault(inc.get("incident_id"), inc)
            if t["name"] == "incident_stats" and t.get("raw"):
                try:
                    st.dataframe(json.loads(t["raw"]).get("rows", []), hide_index=True)
                except json.JSONDecodeError:
                    pass
        if sources:
            st.markdown("**Incidents retrieved**")
            st.dataframe(
                [
                    {
                        "incident": iid,
                        "summary": s.get("short_description"),
                        "priority": s.get("priority"),
                        "state": s.get("state"),
                        "CI": s.get("cmdb_ci") or s.get("business_service"),
                        "cosine": s.get("cosine_similarity"),
                    }
                    for iid, s in sources.items()
                ],
                hide_index=True,
                use_container_width=True,
            )


def render_message(msg: dict) -> None:
    with st.chat_message(msg["role"]):
        if msg.get("thinking"):
            with st.expander("Reasoning summary"):
                st.markdown(msg["thinking"])
        render_tools(msg.get("tools", []))
        st.markdown(msg["content"])


# --------------------------------------------------------------------------------------------------
# Chat
# --------------------------------------------------------------------------------------------------
st.header("Incident Analyst")
st.caption("Ask about past ServiceNow incidents. Answers are grounded in the Delta Lake incident store and cite incident numbers.")

if not has_credentials():
    st.warning("Set `ANTHROPIC_API_KEY` in the `.env` file at the project root, then restart the app.")

for m in st.session_state.history:
    render_message(m)

prompt = st.chat_input("Describe a problem or ask about incident trends...") or st.session_state.pending
st.session_state.pending = None

if prompt:
    st.session_state.history.append({"role": "user", "content": prompt})
    render_message(st.session_state.history[-1])

    with st.chat_message("assistant"):
        status = st.status("Thinking...", expanded=False)
        text_box = st.empty()
        text, thinking, tools = "", "", []
        tool_by_id: dict[str, dict] = {}
        config = {"configurable": {"thread_id": st.session_state.thread_id}}
        try:
            for mode, data in bundle.agent.stream(
                {"messages": [{"role": "user", "content": prompt}]}, config, stream_mode=["messages", "updates"]
            ):
                if mode == "messages":
                    chunk, _meta = data
                    if not isinstance(chunk, AIMessageChunk):
                        continue
                    for b in _blocks(chunk.content):
                        if b.get("type") == "text":
                            text += b.get("text", "")
                            text_box.markdown(text + "▌")
                        elif b.get("type") in ("thinking", "reasoning"):
                            thinking += b.get("thinking") or b.get("reasoning") or ""
                elif mode == "updates":
                    for _node, update in data.items():
                        for m in (update or {}).get("messages", []):
                            if isinstance(m, AIMessage) and m.tool_calls:
                                for tc in m.tool_calls:
                                    entry = {"name": tc["name"], "args": tc["args"]}
                                    tool_by_id[tc["id"]] = entry
                                    tools.append(entry)
                                    status.update(label=f"Calling {tc['name']}...")
                                    status.write(f"`{tc['name']}`({_fmt_args(tc['args'])})")
                                # Text produced before a tool call belongs to an intermediate step.
                                if text:
                                    text += "\n\n"
                            elif isinstance(m, ToolMessage):
                                entry = tool_by_id.get(m.tool_call_id)
                                if entry is not None:
                                    entry["raw"] = m.content if isinstance(m.content, str) else json.dumps(m.content)
                                    entry["summary"], entry["incidents"] = _summarise_tool_result(entry["name"], entry["raw"])
            status.update(label=f"Done · {len(tools)} tool call(s)", state="complete")
        except Exception as e:
            status.update(label="Failed", state="error")
            text = text or f"**Error:** {e}"
        text_box.markdown(text)

    st.session_state.history.append({"role": "assistant", "content": text, "tools": tools, "thinking": thinking})
    st.rerun()
