"""The Claude request the agent sends must suit Opus 5.5. No API call is made."""

from langchain_core.messages import HumanMessage

from incident_rag.agent.graph import FALLBACK_BETA, build_agent, build_llm


def test_request_payload(settings, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-not-used")
    llm = build_llm(settings)
    payload = llm._get_request_payload([HumanMessage("hi")])
    assert payload["model"] == "claude-opus-5-5"
    assert "temperature" not in payload and "top_p" not in payload
    assert payload["output_config"]["effort"] == "medium"
    assert payload["thinking"]["type"] == "adaptive"
    assert payload["fallbacks"] == "default"
    assert FALLBACK_BETA in payload["betas"]


def test_fallbacks_can_be_disabled(settings, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-not-used")
    settings.enable_fallbacks = False
    payload = build_llm(settings)._get_request_payload([HumanMessage("hi")])
    assert "fallbacks" not in payload and not payload.get("betas")


def test_agent_graph_builds(settings, embedder, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-not-used")
    bundle = build_agent(settings, embedder=embedder)
    assert {"model", "tools"} <= set(bundle.agent.get_graph().nodes)
