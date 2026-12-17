"""The LangGraph agent: Claude + incident tools + per-conversation memory."""

from __future__ import annotations

from dataclasses import dataclass

from langchain.agents import create_agent
from langchain_anthropic import ChatAnthropic
from langgraph.checkpoint.memory import InMemorySaver

from incident_rag.agent.prompts import system_prompt
from incident_rag.agent.tools import build_tools
from incident_rag.config import Settings
from incident_rag.lake.store import IncidentStore
from incident_rag.rag.embeddings import get_embedder
from incident_rag.rag.retriever import IncidentSearch

FALLBACK_BETA = "server-side-fallback-2026-07-01"


def build_llm(settings: Settings) -> ChatAnthropic:
    """Claude chat model configured for Opus 5.5.

    - No temperature/top_p: Opus 5.5 rejects sampling parameters.
    - Thinking is always on for this model; effort (output_config.effort) is the depth control,
      and its API default is `medium`, so it is set explicitly from settings.
    - display="summarized" returns a readable reasoning summary the UI can show.
    - Server-side refusal fallbacks route a declined request to another model automatically.
    - Credentials: ANTHROPIC_API_KEY (or any credential the Anthropic SDK resolves on its own).
    """
    kwargs: dict = {}
    betas: list[str] = []
    if settings.enable_fallbacks:
        betas.append(FALLBACK_BETA)
        kwargs["fallbacks"] = "default"
    return ChatAnthropic(
        model=settings.llm_model,
        max_tokens=settings.max_tokens,
        reasoning_effort=settings.effort,
        thinking={"type": "adaptive", "display": "summarized"},
        betas=betas or None,
        model_kwargs=kwargs,
        streaming=True,
    )


@dataclass
class AgentBundle:
    agent: object  # CompiledStateGraph
    store: IncidentStore
    search: IncidentSearch


def build_agent(settings: Settings, *, embedder=None, llm=None, checkpointer=None) -> AgentBundle:
    store = IncidentStore(settings)
    search = IncidentSearch(settings, embedder or get_embedder(settings.embedding_model))
    agent = create_agent(
        model=llm or build_llm(settings),
        tools=build_tools(store, search),
        system_prompt=system_prompt(),
        checkpointer=checkpointer or InMemorySaver(),
        name="incident_analyst",
    )
    return AgentBundle(agent, store, search)
