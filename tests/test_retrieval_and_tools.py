import json

from incident_rag.agent.tools import build_tools
from incident_rag.lake.store import IncidentStore
from incident_rag.rag.retriever import HybridDeltaRetriever, IncidentSearch, SearchFilters


def _search(loaded, embedder) -> IncidentSearch:
    return IncidentSearch(loaded, embedder)


def test_hybrid_search_finds_recurring_pattern(loaded, embedder):
    hits = _search(loaded, embedder).search("database connection pool exhausted timeout", k=3)
    ids = [h.incident_id for h in hits]
    assert set(ids[:2]) == {"INC0010003", "INC0010005"}
    assert len(ids) == len(set(ids)), "one hit per incident"
    assert hits[0].keyword_rank is not None and hits[0].vector_rank is not None


def test_filters(loaded, embedder):
    s = _search(loaded, embedder)
    assert {h.incident_id for h in s.search("outage", SearchFilters(priority="P1"), k=10)} == {"INC0010001", "INC0010007"}
    assert {h.incident_id for h in s.search("email", SearchFilters(ci="exch"), k=10)} == {"INC0010001", "INC0010002", "INC0010010"}
    assert [h.incident_id for h in s.search("anything", SearchFilters(state="On Hold"), k=10)] == ["INC0010009"]
    dated = s.search("incident", SearchFilters(date_from="2026-03-01", date_to="2026-03-08"), k=10)
    assert {h.incident_id for h in dated} == {"INC0010007", "INC0010008"}
    assert s.search("email", SearchFilters(ci="no-such-ci")) == []


def test_similar_to(loaded, embedder):
    hits = _search(loaded, embedder).similar_to("INC0010003", k=3)
    assert hits[0].incident_id == "INC0010005"
    assert "INC0010003" not in [h.incident_id for h in hits]


def test_langchain_retriever(loaded, embedder):
    r = HybridDeltaRetriever(search_engine=_search(loaded, embedder), k=2)
    docs = r.invoke("exchange transport service hung")
    assert len(docs) == 2 and docs[0].metadata["incident_id"] in {"INC0010001", "INC0010002"}


def test_tools(loaded, embedder):
    tools = {t.name: t for t in build_tools(IncidentStore(loaded), _search(loaded, embedder))}
    assert set(tools) == {"search_incidents", "get_incident", "find_similar_incidents", "incident_stats"}

    res = json.loads(tools["search_incidents"].invoke({"query": "vpn certificate expired", "k": 2}))
    assert res["results"][0]["incident_id"] == "INC0010004"
    assert "cosine_similarity" in res["results"][0]

    rec = json.loads(tools["get_incident"].invoke({"incident_number": "inc0010007"}))
    assert rec["incident_id"] == "INC0010007" and "logrotate" in rec["close_notes"]
    assert "error" in json.loads(tools["get_incident"].invoke({"incident_number": "INC9999999"}))

    sim = json.loads(tools["find_similar_incidents"].invoke({"incident_number": "INC0010001", "k": 2}))
    assert sim["similar"][0]["incident_id"] == "INC0010002"

    stats = json.loads(tools["incident_stats"].invoke({"group_by": "priority"}))
    assert sum(r["incidents"] for r in stats["rows"]) == 10
    overall = json.loads(tools["incident_stats"].invoke({"open_only": True}))["rows"][0]
    assert overall["incidents"] == 3  # In Progress, On Hold, New
    by_month = json.loads(tools["incident_stats"].invoke({"group_by": "opened_month", "ci": "ORA-ERP"}))["rows"]
    assert {r["opened_month"] for r in by_month} == {"2026-01", "2026-02"}
    p1 = json.loads(tools["incident_stats"].invoke({"priority": "P1"}))["rows"][0]
    assert p1["incidents"] == 2 and p1["mean_hours_to_resolve"] > 0


def test_tools_before_any_data(settings, embedder):
    tools = {t.name: t for t in build_tools(IncidentStore(settings), IncidentSearch(settings, embedder))}
    assert "error" in json.loads(tools["search_incidents"].invoke({"query": "x"}))
    assert "error" in json.loads(tools["incident_stats"].invoke({}))
