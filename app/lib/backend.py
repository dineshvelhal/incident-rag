"""What the pages need from `incident_rag`: the agent, the embedding model and the state of the data."""
from __future__ import annotations

import os
from dataclasses import dataclass

import streamlit as st

from incident_rag.agent.graph import AgentBundle, build_agent
from incident_rag.agent.resolve import Resolver
from incident_rag.config import get_settings
from incident_rag.lake.store import row_count, table_history
from incident_rag.rag import embeddings
from incident_rag.servicenow.client import ServiceNowClient
from incident_rag.servicenow.ticket import fetch_record, list_open


@dataclass
class DataStatus:
    incidents: int
    chunks: int
    last_load: str | None  # ISO time of the last change to the incident table


def get_embedder():
    """The embedding model. Shared by the agent and the pipeline, so it is loaded only once."""
    return embeddings.get_embedder(get_settings().embedding_model)


@st.cache_resource(show_spinner="Preparing the assistant...")
def get_bundle() -> AgentBundle:
    """The agent with its search index, shared by all browser sessions. Notices new data by itself."""
    return build_agent(get_settings(), embedder=get_embedder())


@st.cache_resource(show_spinner=False)
def get_resolver() -> Resolver:
    """The resolution workflow. Shares the data and the search index with the agent."""
    bundle = get_bundle()
    return Resolver(get_settings(), bundle.store, bundle.search)


def data_status() -> DataStatus:
    """Cheap enough to call on every rerun: reads table metadata, never the incidents or the model."""
    s = get_settings()
    last = table_history(str(s.silver_path), 1)
    return DataStatus(row_count(str(s.silver_path)), row_count(str(s.gold_path)), last[0]["timestamp"] if last else None)


def has_credentials() -> bool:
    return bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"))


@st.cache_data(ttl=60, show_spinner="Reading open tickets from ServiceNow...")
def open_tickets() -> dict[str, str]:
    """Number and short description of the open incidents in ServiceNow, newest first."""
    client = ServiceNowClient.from_settings(get_settings())
    try:
        return list_open(client)
    finally:
        client.close()


def read_ticket(number: str) -> dict[str, str]:
    """All filled fields of one ServiceNow incident."""
    client = ServiceNowClient.from_settings(get_settings())
    try:
        return fetch_record(client, number)
    finally:
        client.close()
