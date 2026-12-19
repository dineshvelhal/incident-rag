"""Test tickets must never reach the knowledge base, whichever way they arrive."""

from datetime import date

import pandas as pd
from deltalake import DeltaTable

from incident_rag.pipeline import run_pipeline
from incident_rag.rag.retriever import IncidentSearch

ROWS = [
    ("INC1", "2026-10-31 23:59:59", "Closed"),
    ("INC2", "2026-10-15 08:00:00", "Resolved"),
    ("INC3", "2026-10-20 08:00:00", "In Progress"),  # not solved
    ("INC4", "2026-11-01 00:00:00", "New"),  # test ticket
    ("INC5", "2026-11-12 08:00:00", "Closed"),  # test ticket, closed later by someone
    ("INC6", "", "Closed"),  # no open date, so it can't be checked
]


def _upload(settings):
    df = pd.DataFrame(ROWS, columns=["number", "opened_at", "state"])
    df["short_description"] = "Payments slow " + df["number"]
    df.to_csv(settings.landing_dir / "upload.csv", index=False)


def _ids(path):
    return sorted(set(DeltaTable(str(path)).to_pandas(engine="datafusion")["incident_id"]))


def test_limits_hold_for_a_manual_upload(settings, embedder):
    settings.kb_opened_before, settings.kb_closed_only = date(2026, 11, 1), True
    _upload(settings)
    result = run_pipeline(settings, embedder)
    assert result.ingested.excluded == 4
    assert any("kept out by knowledge base limits: 4" in line for line in result.summary_lines())
    assert _ids(settings.silver_path) == _ids(settings.gold_path) == ["INC1", "INC2"]
    assert {h.incident_id for h in IncidentSearch(settings, embedder).search("payments slow", k=15)} == {"INC1", "INC2"}


def test_limits_hold_on_a_second_ingest(settings, embedder):
    """The merge path, after the table exists."""
    settings.kb_opened_before, settings.kb_closed_only = date(2026, 11, 1), True
    _upload(settings)
    run_pipeline(settings, embedder)
    again = run_pipeline(settings, embedder).ingested
    assert (again.inserted, again.excluded) == (0, 4)
    assert _ids(settings.silver_path) == ["INC1", "INC2"]


def test_everything_rejected_gives_an_empty_knowledge_base(settings, embedder):
    settings.kb_opened_before = date(2020, 1, 1)
    _upload(settings)
    assert run_pipeline(settings, embedder).indexed.incidents_total == 0


def test_limits_are_off_by_default(settings, embedder):
    _upload(settings)
    result = run_pipeline(settings, embedder)
    assert (result.ingested.inserted, result.ingested.excluded) == (6, 0)
