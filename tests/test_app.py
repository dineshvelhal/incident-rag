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
    assert len(PAGES) == 7 and all(f'"{p}"' in menu for p in PAGES)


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


def test_resolve_page_shows_the_steps_and_keeps_them(app, loaded, monkeypatch):
    from incident_rag.agent.resolve import Cause, Option, Resolution, Result, Step

    class FakeResolver:
        store = backend.get_bundle().store

        def stream(self, ticket):
            self.ticket = ticket
            yield "search", {}

        def result(self, state):
            o = Option(cause="Leak", permanent=True, steps=[Step(action="Deploy 1.2", incidents=["INC1"])], verify="Watch it", replaces="Restarts")
            return Result(self.ticket, "clear_match", "r", Resolution(summary="Known leak.", check_first=None, options=[o]),
                          [Cause(cause="Leak", incidents=["INC1"], why="w")], [{"incident_id": "INC1", "short_description": "Pool"}])

    fake = FakeResolver()
    monkeypatch.setattr(backend, "get_resolver", lambda: fake)
    from lib import copy_button

    copied = []
    monkeypatch.setattr(copy_button, "copy_button", lambda text, key: copied.append(text))
    record = {"number": "INC8", "short_description": "Payments slow", "description": "Since 9:00\nTimeouts", "priority": "2 - High", "reopen_count": "3", "sys_id": "abc123"}
    monkeypatch.setattr(backend, "open_tickets", lambda: {"INC9": "Newest", "INC8": "Payments slow"})
    monkeypatch.setattr(backend, "read_ticket", lambda number: record | {"number": number})
    page = "app_pages/assistant/resolve_page.py"
    at = app.run().switch_page(page).run()
    assert at.selectbox[0].options == ["INC9 - Newest", "INC8 - Payments slow"]
    assert "Find a resolution" not in [b.label for b in at.button]  # only once a ticket is loaded

    at.selectbox[0].select("INC8")
    at = next(b for b in at.button if b.label == "Get ticket").click().run()
    box = next(e for e in at.expander if e.label == "Ticket INC8")
    assert box.proto.expanded and "Since 9:00\nTimeouts" in [t.value for t in box.text]
    shown = [m.value for m in box.markdown]
    assert any("Priority" in v and "2 \\- High" in v for v in shown) and any("Reopen count" in v and "3" in v for v in shown)
    assert not any("abc123" in v for v in shown)  # hidden field
    assert not box.button and any("no configuration item" in c.value for c in at.caption)

    at = next(b for b in at.button if b.label == "Find a resolution").click().run()
    assert not at.exception and "Known leak." in at.success[0].value and fake.ticket.ci is None
    assert "Deploy 1.2" in texts(at)
    assert not next(e for e in at.expander if e.label == "Ticket INC8").proto.expanded  # makes room for the result
    assert "Copy as text" not in [e.label for e in at.expander] and "Deploy 1.2" in copied[-1]  # a button, not an expander
    at = at.switch_page("app_pages/home/home_page.py").run().switch_page(page).run()
    assert "Known leak." in at.success[0].value and at.selectbox[0].value == "INC8"
    at = next(b for b in at.button if b.label == "Get ticket").click().run()
    assert next(e for e in at.expander if e.label == "Ticket INC8").proto.expanded and not at.success


def test_resolve_page_shows_a_servicenow_error(app, loaded, monkeypatch):
    from incident_rag.servicenow.client import ServiceNowError

    def fail():
        raise ServiceNowError("Login failed")

    monkeypatch.setattr(backend, "open_tickets", fail)
    at = app.run().switch_page("app_pages/assistant/resolve_page.py").run()
    assert not at.exception and "Login failed" in at.error[0].value


@pytest.fixture
def scores(app, loaded, monkeypatch, tmp_path):
    """The scores page with one good and one bad saved result, and a scoring function that waits to be stopped."""
    import threading

    from incident_rag.synth import evaluate as ev
    from lib import scoring

    (loaded.data_dir / "servicenow_manifest.jsonl").write_text('{"number": "INC1", "seed_id": "irag-test-0004"}\n', encoding="utf-8")
    base = {"family": "f", "reasoning": "Because.", "warnings": [], "causes_wrong": [], "usd": 0.1}
    good = base | {"seed_id": "irag-test-0004", "kind": "no_precedent", "verdict": "no_precedent", "verdict_right": True, "causes_found": None,
                   "causes_expected": None, "resolution": None, "grade": None}
    bad = base | {"seed_id": "irag-test-0001", "kind": "known", "verdict": "several_causes", "verdict_right": False, "causes_found": 1, "causes_expected": 1,
                  "resolution": {"summary": "s", "check_first": "c", "options": []},
                  "grade": {"steps_expected": 4, "steps_found": 3, "harmful": ["rm -rf"], "check_right": None, "newer_fix": None}}
    monkeypatch.setattr(ev, "EVAL_DIR", tmp_path / "eval")
    (tmp_path / "eval").mkdir()
    (tmp_path / "eval" / "resolve.jsonl").write_text("".join(json.dumps(r) + "\n" for r in (good, bad)), encoding="utf-8")
    begun, calls = threading.Event(), []

    def fake(resolver, test, truth, labels, to_seed, out, progress, stopped):
        calls.append(len(test))
        begun.set()
        while not stopped():
            threading.Event().wait(0.01)

    monkeypatch.setattr(scoring, "evaluate", fake)
    yield app.run().switch_page("app_pages/assistant/test_scores_page.py").run(), calls, begun
    scoring.get_scoring().stop()


def test_scores_page_shows_results(scores):
    at, _, _ = scores
    assert not at.exception, [e.value for e in at.exception]
    metrics = {m.label: m.value for m in at.metric}
    assert metrics["Tickets scored"] == "2/100" and metrics["Right decision"] == "50%" and metrics["Steps found"] == "75%" and metrics["Harmful steps"] == "1"
    table = at.dataframe[0].value
    assert table["problems"].tolist() == ["wrong decision, steps missed, harmful step", ""]  # problems first


def test_scoring_costs_money_so_it_asks_first_and_can_be_stopped(scores):
    from lib import scoring

    at, calls, begun = scores
    at = next(b for b in at.button if b.label.startswith("Score ")).click().run()
    assert "costs about" in texts(at) and not calls  # nothing runs before the confirmation
    next(b for b in at.button if b.label == "Start").click().run()
    assert begun.wait(5) and len(calls) == 1
    run = scoring.get_scoring()
    assert run.running and not run.start(None, None, None, 1)  # never two at once
    run.stop()
    run._thread.join(5)
    assert not run.running
