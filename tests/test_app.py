"""The Streamlit app: every page renders, and the functions that moved out of the sidebar still work. No API calls."""

import json
from pathlib import Path

import pytest
import streamlit as st
from langchain.agents import create_agent
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, AIMessageChunk, ToolMessage
from langchain_core.outputs import ChatGenerationChunk
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver
from streamlit.testing.v1 import AppTest

from incident_rag.config import PROJECT_ROOT, get_settings
from lib import backend, chat_lib
from tests.conftest import FIXTURE_CSV

APP = PROJECT_ROOT / "app"
PAGES = sorted(p.relative_to(APP).as_posix() for p in (APP / "app_pages").rglob("*_page.py"))


class FakeModel(GenericFakeChatModel):
    seen: list = []

    def bind_tools(self, tools, **kwargs):
        return self

    def _stream(self, messages, *args, **kwargs):
        self.seen.append(list(messages))
        m = next(self.messages)
        calls = [{"name": c["name"], "args": json.dumps(c["args"]), "id": c["id"], "index": i} for i, c in enumerate(m.tool_calls)]
        yield ChatGenerationChunk(message=AIMessageChunk(content=m.content, tool_call_chunks=calls))


@tool
def get_incident(incident_id: str) -> str:
    """Look up an incident."""
    return '{"incident_id": "INC1", "short_description": "Mail down"}'


def make_agent(*replies):
    model = FakeModel(messages=iter(replies), seen=[])
    return create_agent(model=model, tools=[get_incident], checkpointer=InMemorySaver()), model


def tool_call(n):
    return AIMessage("", tool_calls=[{"name": "get_incident", "args": {"incident_id": "INC1"}, "id": f"call{n}"}])


@pytest.fixture
def app(settings, embedder, monkeypatch):
    """The app on a temporary, empty data folder."""
    monkeypatch.setenv("INCIDENT_RAG_DATA_DIR", str(settings.data_dir))
    monkeypatch.setenv("INCIDENT_RAG_KB_OPENED_BEFORE", "2100-01-01")
    monkeypatch.setenv("INCIDENT_RAG_KB_CLOSED_ONLY", "false")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-not-used")
    monkeypatch.setattr("incident_rag.rag.embeddings.get_embedder", lambda name: embedder)
    get_settings.cache_clear()
    st.cache_resource.clear()
    yield AppTest.from_file(str(APP / "streamlit_app.py"), default_timeout=30)
    get_settings.cache_clear()
    st.cache_resource.clear()


def texts(at) -> str:
    return " ".join(e.value for kind in ("markdown", "subheader", "info", "warning", "error", "code") for e in getattr(at, kind))


def test_every_page_file_is_in_the_menu():
    menu = Path(APP / "app_pages" / "menu.py").read_text(encoding="utf-8")
    assert len(PAGES) == 5 and all(f'"{p}"' in menu for p in PAGES)


@pytest.mark.parametrize("page", PAGES)
def test_pages_render_without_data(app, page):
    at = app.run().switch_page(page).run()
    assert not at.exception, [e.value for e in at.exception]
    assert "No incidents loaded" in " ".join(m.value for m in at.sidebar.caption)


@pytest.mark.parametrize("page", PAGES)
def test_pages_render_with_data(app, loaded, page):
    at = app.run().switch_page(page).run()
    assert not at.exception, [e.value for e in at.exception]
    status = " ".join(m.value for m in at.sidebar.caption)
    assert "incidents" in status and "Search index ready" in status and "API key set" in status


def test_missing_api_key_is_shown_on_every_page(app, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    at = app.run()
    assert not at.exception and "API key missing" in " ".join(m.value for m in at.sidebar.caption)


def test_upload_and_rebuild(app, settings):
    at = app.run().switch_page("app_pages/data/load_data_page.py").run()
    assert {b.label: b.disabled for b in at.button} == {"Load": True, "Rebuild index": True}
    at.file_uploader[0].upload(FIXTURE_CSV.name, FIXTURE_CSV.read_bytes(), "text/csv").run()
    next(b for b in at.button if b.label == "Load").click().run()
    assert not at.exception and "inserted" in at.code[0].value
    n = backend.data_status().incidents
    assert n > 0 and f"{n:,} incidents" in " ".join(m.value for m in at.sidebar.caption)
    next(b for b in at.button if b.label == "Rebuild index").click().run()
    assert f"{n} of {n} incidents embedded" in at.code[0].value


def test_a_failed_load_is_reported(app):
    at = app.run().switch_page("app_pages/data/load_data_page.py").run()
    at.file_uploader[0].upload("wrong.csv", b"a,b\n1,2\n", "text/csv").run()
    next(b for b in at.button if b.label == "Load").click().run()
    assert not at.exception and "The load failed" in at.error[0].value


def test_conversation_survives_switching_pages(app, loaded, monkeypatch):
    agent, _ = make_agent(tool_call(1), AIMessage("INC1 was fixed by a restart."))
    monkeypatch.setattr(backend, "get_bundle", lambda: type("B", (), {"agent": agent}))
    at = app.run().switch_page("app_pages/assistant/chat_page.py").run()
    at.button(key="sample-Find incidents similar to the most recent P1.").click().run()
    assert not at.exception, [e.value for e in at.exception]
    assert "INC1 was fixed by a restart." in texts(at)
    at.switch_page("app_pages/home/home_page.py").run()
    at.switch_page("app_pages/assistant/chat_page.py").run()
    assert "INC1 was fixed by a restart." in texts(at) and len(at.chat_message) == 2
    next(b for b in at.button if b.label == "New conversation").click().run()
    assert len(at.chat_message) == 0


class PageSwitch(BaseException):
    """Streamlit stops a script with a BaseException when the user opens another page."""


@pytest.mark.parametrize("earlier_turn", [False, True])
def test_interrupted_answer_does_not_break_the_conversation(monkeypatch, earlier_turn):
    first = [AIMessage("First answer.")] if earlier_turn else []
    agent, model = make_agent(*first, tool_call(1), AIMessage("Second answer."), AIMessage("Third answer."))
    chat = {"thread_id": "t", "messages": [], "resume_from": None}
    if earlier_turn:
        chat_lib.answer(agent, chat, "question 1")

    def stop(*args):
        raise PageSwitch

    with monkeypatch.context() as m:
        m.setattr(chat_lib, "_add_update", stop)  # right after Claude asked for a tool
        with pytest.raises(PageSwitch):
            chat_lib.answer(agent, chat, "question 2")
    assert not chat["messages"][-1]["finished"]

    chat_lib.answer(agent, chat, "question 3")
    assert "answer." in chat["messages"][-1]["content"] and chat["resume_from"] is None
    sent = model.seen[-1]
    asked = [c["id"] for m in sent if isinstance(m, AIMessage) for c in m.tool_calls]
    assert asked == [m.tool_call_id for m in sent if isinstance(m, ToolMessage)]  # every tool call has its result
    said = [m.content for m in sent if m.type == "human"]
    assert said == (["question 1"] if earlier_turn else []) + ["question 3"]


def test_unfinished_answer_is_explained(app, loaded):
    at = app.run()
    at.session_state["chat"] = {"thread_id": "t", "resume_from": None, "messages": [
        {"role": "user", "content": "question"},
        {"role": "assistant", "content": "", "tools": [], "thinking": "", "finished": False},
    ]}
    at.switch_page("app_pages/assistant/chat_page.py").run()
    assert not at.exception and chat_lib.STOPPED in [c.value for c in at.caption]


def test_failed_answer_does_not_break_the_conversation():
    agent, model = make_agent(AIMessage("First answer."), tool_call(1))  # then the model runs dry and raises
    chat = {"thread_id": "t", "messages": [], "resume_from": None}
    chat_lib.answer(agent, chat, "question 1")
    chat_lib.answer(agent, chat, "question 2")
    assert "**Error:**" in chat["messages"][-1]["content"]
    model.messages = iter([AIMessage("Third answer.")])
    chat_lib.answer(agent, chat, "question 3")
    assert [m.content for m in model.seen[-1] if m.type in ("human", "ai")] == ["question 1", "First answer.", "question 3"]


def test_table_history_shows_the_rag_settings(app, settings):
    at = app.run().switch_page("app_pages/data/table_history_page.py").run()
    assert not at.exception
    built, searched = (" ".join(map(str, t.value.reset_index().to_numpy().ravel())) for t in at.table)
    assert f"Chunk size `{settings.chunk_size:,}`" in built and f"Chunk overlap `{settings.chunk_overlap:,}`" in built
    assert f"Incidents returned `{settings.default_k}`" in searched


def test_settings_page_shows_every_llm_and_rag_setting_but_no_secrets(app, monkeypatch):
    values = {"LLM_MODEL": "claude-x", "EFFORT": "xhigh", "MAX_TOKENS": "12345", "ENABLE_FALLBACKS": "false", "EMBEDDING_MODEL": "org/emb-x",
              "CHUNK_SIZE": "777", "CHUNK_OVERLAP": "77", "DEFAULT_K": "7", "CANDIDATE_POOL": "44", "RRF_K": "33",
              "KB_OPENED_BEFORE": "2030-02-03", "KB_CLOSED_ONLY": "true", "SOURCE_TIMEZONE": "Asia/Kolkata", "SN_PASSWORD": "top-secret"}
    for name, value in values.items():
        monkeypatch.setenv(f"INCIDENT_RAG_{name}", value)
    get_settings.cache_clear()
    at = app.run().switch_page("app_pages/settings/llm_rag_settings_page.py").run()
    assert not at.exception and len(at.table) == 4
    shown = " ".join(str(v) for t in at.table for v in t.value.reset_index().to_numpy().ravel())
    for v in ("claude-x", "xhigh", "12,345", "emb-x", "777", "77", "7", "44", "33", "03 Feb 2030", "Asia/Kolkata"):
        assert f"`{v}`" in shown, v
    assert "Fallback model `off`" in shown and "Resolved or Closed only `on`" in shown
    assert "top-secret" not in shown and "test-key-not-used" not in shown
