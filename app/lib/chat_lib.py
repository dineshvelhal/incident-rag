"""The conversation with the agent: state, streaming one answer, and showing messages."""
from __future__ import annotations

import json
import logging
import uuid
from typing import Any

import streamlit as st
from langchain_core.messages import AIMessage, AIMessageChunk, ToolMessage

LOG = logging.getLogger(__name__)
STOPPED = "Stopped before the answer was finished. Ask again to get the full answer."


# ---------------------------------------------------------------- state
def get_chat() -> dict:
    """This session's conversation. It survives switching pages.

    messages:    what is shown, [{"role", "content", "tools", "thinking", "finished"}]
    thread_id:   the agent's memory of this conversation
    resume_from: checkpoint to continue from after a failed or interrupted answer, else None
    """
    if "chat" not in st.session_state:
        st.session_state["chat"] = {}
        new_conversation()
    return st.session_state["chat"]


def new_conversation() -> None:
    st.session_state["chat"].update(thread_id=str(uuid.uuid4()), messages=[], resume_from=None)


# ---------------------------------------------------------------- answering
def answer(agent, chat: dict, prompt: str) -> None:
    """Stream the agent's answer to the page and add it to the conversation.

    Opening another page stops this function, but only at its next Streamlit call. The new page can be up,
    and the user back in the chat, before that. So `chat` is made ready for an unfinished answer before the
    agent starts: the next question then continues from before this one. Otherwise the agent's memory could
    end with a tool call that has no result, and Claude would reject every further question.
    """
    thread_id = chat["thread_id"]
    config: dict = {"configurable": {"thread_id": thread_id}}
    if chat["resume_from"]:
        config["configurable"]["checkpoint_id"] = chat["resume_from"]
    before = agent.get_state(config).config["configurable"].get("checkpoint_id")

    msg = {"role": "assistant", "content": "", "tools": [], "thinking": "", "finished": False}
    chat["messages"].append(msg)
    chat["resume_from"] = before
    if before is None:  # the first question: there is no earlier state to continue from
        chat["thread_id"] = str(uuid.uuid4())

    tool_by_id: dict[str, dict] = {}
    with st.chat_message("assistant"):
        status = st.status("Thinking...", expanded=False)
        text_box = st.empty()
        try:
            for mode, data in agent.stream({"messages": [{"role": "user", "content": prompt}]}, config, stream_mode=["messages", "updates"]):
                if mode == "messages":
                    _add_chunk(msg, data[0], text_box)
                else:
                    _add_update(msg, data, tool_by_id, status)
        except Exception as e:
            LOG.exception("The agent failed")
            msg.update(content=f"{msg['content']}\n\n**Error:** {e}".strip(), finished=True)
            return
        msg["finished"] = True
        if chat["messages"] and chat["messages"][-1] is msg:  # not if the user has moved on meanwhile
            chat.update(thread_id=thread_id, resume_from=None)
        status.update(label=f"Done · {len(msg['tools'])} tool call(s)", state="complete")
        text_box.markdown(msg["content"])


def _add_chunk(msg: dict, chunk: Any, text_box) -> None:
    if not isinstance(chunk, AIMessageChunk):
        return
    for b in _blocks(chunk.content):
        if b.get("type") == "text":
            msg["content"] += b.get("text", "")
            text_box.markdown(msg["content"] + "▌")
        elif b.get("type") in ("thinking", "reasoning"):
            msg["thinking"] += b.get("thinking") or b.get("reasoning") or ""


def _add_update(msg: dict, data: dict, tool_by_id: dict[str, dict], status) -> None:
    for update in data.values():
        for m in (update or {}).get("messages", []):
            if isinstance(m, AIMessage) and m.tool_calls:
                for tc in m.tool_calls:
                    tool_by_id[tc["id"]] = entry = {"name": tc["name"], "args": tc["args"]}
                    msg["tools"].append(entry)
                    status.update(label=f"Calling {tc['name']}...")
                    status.write(f"`{tc['name']}`({_fmt_args(tc['args'])})")
                if msg["content"]:  # text written before a tool call belongs to an intermediate step
                    msg["content"] += "\n\n"
            elif isinstance(m, ToolMessage) and (entry := tool_by_id.get(m.tool_call_id)) is not None:
                entry["raw"] = m.content if isinstance(m.content, str) else json.dumps(m.content)
                entry["summary"], entry["incidents"] = _summarise_tool_result(entry["name"], entry["raw"])


# ---------------------------------------------------------------- showing messages
def render_message(msg: dict) -> None:
    with st.chat_message(msg["role"]):
        if msg.get("thinking"):
            with st.expander("Reasoning summary"):
                st.markdown(msg["thinking"])
        _render_tools(msg.get("tools", []))
        st.markdown(msg["content"])
        if not msg.get("finished", True):
            st.caption(STOPPED)


def _render_tools(tools: list[dict]) -> None:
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
            )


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
