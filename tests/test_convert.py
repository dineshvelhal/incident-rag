import pandas as pd
import pyarrow.parquet as pq
import pytest

from incident_rag.sources.servicenow_csv import (
    ColumnMappingError,
    convert_csv,
    map_columns,
    normalise_level,
    normalise_priority,
    normalise_state,
)
from tests.conftest import FIXTURE_CSV


def test_convert_fixture(settings, landed_csv):
    r = convert_csv(landed_csv, settings)
    assert r.rows == 10
    assert r.missing == ["comments"]
    assert r.unmapped == []
    assert not landed_csv.exists(), "CSV should be moved to processed/"
    assert list(settings.processed_dir.glob("*.csv"))

    t = pq.read_table(r.output).to_pandas().set_index("incident_id")
    inc = t.loc["INC0010001"]
    assert inc["priority"] == "P1" and inc["priority_label"] == "Critical"
    assert inc["impact"] == "High" and inc["state"] == "Closed"
    assert inc["cmdb_ci"] == "EXCH-PROD-01" and inc["business_service"] == "Email"
    assert "\n" in inc["description"], "multi-line quoted text must survive"
    assert inc["opened_at"] == pd.Timestamp("2026-01-05 08:12:44", tz="UTC")
    assert pd.isna(t.loc["INC0010005"]["resolved_at"])


def test_label_headers_and_timezone(settings, tmp_path):
    df = pd.read_csv(FIXTURE_CSV, dtype=str, keep_default_na=False, encoding="utf-8-sig")
    df = df.rename(columns={"number": "Number", "short_description": "Short description", "opened_at": "Opened",
                            "assignment_group": "Assignment group", "cmdb_ci": "Configuration item"})
    p = tmp_path / "labels.csv"
    df.to_csv(p, index=False, encoding="utf-8-sig")
    settings.source_timezone = "Asia/Kolkata"
    r = convert_csv(p, settings, move_processed=False)
    t = pq.read_table(r.output).to_pandas().set_index("incident_id")
    assert t.loc["INC0010001", "assignment_group"] == "Messaging Ops"
    assert t.loc["INC0010001", "cmdb_ci"] == "EXCH-PROD-01"
    # 08:12:44 IST == 02:42:44 UTC
    assert t.loc["INC0010001", "opened_at"] == pd.Timestamp("2026-01-05 02:42:44", tz="UTC")


def test_missing_required_column(settings, tmp_path):
    p = tmp_path / "bad.csv"
    p.write_text("number,state\nINC1,New\n", encoding="utf-8")
    with pytest.raises(ColumnMappingError):
        convert_csv(p, settings, move_processed=False)


def test_map_columns_prefers_first_alias():
    mapping, unmapped, _ = map_columns(["State", "Incident state", "Extra"], {"state": ["state", "incident_state"]})
    assert mapping == {"State": "state"}
    assert unmapped == ["Incident state", "Extra"]


@pytest.mark.parametrize(
    "raw,expected",
    [("1 - Critical", ("P1", "Critical")), ("3", ("P3", "Moderate")), ("High", ("P2", "High")), ("p4", ("P4", "Low")), (None, (None, None))],
)
def test_normalise_priority(raw, expected):
    assert normalise_priority(raw) == expected


def test_normalise_state_and_level():
    assert normalise_state("6") == "Resolved"
    assert normalise_state("in progress") == "In Progress"
    assert normalise_state("Cancelled") == "Canceled"
    assert normalise_level("2 - Medium") == "Medium"
    assert normalise_level("3") == "Low"
