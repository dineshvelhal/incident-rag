"""Ingest (silver upsert) and incremental index (gold)."""

import os
import time

import pandas as pd
from deltalake import DeltaTable

from incident_rag.lake.index import build_index
from incident_rag.lake.ingest import ingest
from incident_rag.sources.servicenow_csv import convert_csv
from tests.conftest import FIXTURE_CSV, FakeEmbeddings


def _write_update(settings, tmp_path, name, updated_on, close_notes):
    """A second export where INC0010005 got resolved."""
    df = pd.read_csv(FIXTURE_CSV, dtype=str, keep_default_na=False, encoding="utf-8-sig")
    df = df[df["number"] == "INC0010005"].copy()
    df["state"] = "Resolved"
    df["close_notes"] = close_notes
    df["resolved_at"] = updated_on
    df["sys_updated_on"] = updated_on
    p = tmp_path / name
    df.to_csv(p, index=False, encoding="utf-8-sig")
    return p


def _silver(settings) -> pd.DataFrame:
    return DeltaTable(str(settings.silver_path)).to_pandas(engine="datafusion").set_index("incident_id")


def test_ingest_is_idempotent(settings, landed_csv):
    convert_csv(landed_csv, settings)
    first = ingest(settings)
    assert (first.inserted, first.updated) == (10, 0)
    again = ingest(settings)
    assert (again.inserted, again.updated) == (0, 0)
    assert len(_silver(settings)) == 10


def test_newer_export_updates_older_does_not(settings, landed_csv, tmp_path):
    convert_csv(landed_csv, settings)
    ingest(settings)

    newer = _write_update(settings, tmp_path, "newer.csv", "2026-02-12 10:00:00", "Raised pool max and fixed ZFI_RECON leak.")
    time.sleep(1.1)  # distinct export timestamp in the bronze file name
    os.utime(newer)
    convert_csv(newer, settings, move_processed=False)
    r = ingest(settings)
    assert r.updated == 1
    row = _silver(settings).loc["INC0010005"]
    assert row["state"] == "Resolved" and "ZFI_RECON" in row["close_notes"]

    older = _write_update(settings, tmp_path, "older.csv", "2026-02-10 12:00:00", "stale copy")
    time.sleep(1.1)
    os.utime(older)
    convert_csv(older, settings, move_processed=False)
    r = ingest(settings)
    assert r.updated == 0
    assert "ZFI_RECON" in _silver(settings).loc["INC0010005"]["close_notes"]


def test_index_is_incremental(settings, landed_csv, tmp_path):
    emb = FakeEmbeddings()
    convert_csv(landed_csv, settings)
    ingest(settings)

    r = build_index(settings, emb)
    assert (r.embedded, r.incidents_total) == (10, 10)
    assert build_index(settings, emb).embedded == 0

    p = _write_update(settings, tmp_path, "upd.csv", "2026-02-12 10:00:00", "Fixed.")
    convert_csv(p, settings, move_processed=False)
    ingest(settings)
    r = build_index(settings, emb)
    assert r.embedded == 1

    gold = DeltaTable(str(settings.gold_path)).to_pandas(engine="datafusion")
    assert gold["chunk_id"].is_unique
    assert set(gold["incident_id"]) == set(_silver(settings).index)
    assert gold.loc[gold.incident_id == "INC0010005", "state"].iloc[0] == "Resolved"


def test_embedding_model_change_reembeds_all(loaded):
    other = FakeEmbeddings(dim=64)
    other.model_name = "another-model"
    assert build_index(loaded, other).embedded == 10
