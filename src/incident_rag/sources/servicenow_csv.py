"""ServiceNow incident CSV export -> normalised bronze Parquet.

The converter is deliberately forgiving about the *shape* of the export (header style, column
order, extra columns, BOM, multi-line quoted text) and strict about the *meaning* of the values
it keeps (priority, state and dates are normalised to one vocabulary).
"""

from __future__ import annotations

import logging
import re
import shutil
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import yaml

from incident_rag.config import Settings
from incident_rag.lake.schema import BRONZE_SCHEMA, DATE_FIELDS

log = logging.getLogger(__name__)

PRIORITY_LABELS = {1: "Critical", 2: "High", 3: "Moderate", 4: "Low", 5: "Planning"}
IMPACT_URGENCY_LABELS = {1: "High", 2: "Medium", 3: "Low"}
STATE_CODES = {1: "New", 2: "In Progress", 3: "On Hold", 6: "Resolved", 7: "Closed", 8: "Canceled"}
KNOWN_STATES = {s.lower(): s for s in STATE_CODES.values()} | {"cancelled": "Canceled", "work in progress": "In Progress"}

# Date formats seen in ServiceNow exports, most common first. The first format that parses every
# non-empty value in a column is used for that column.
DATE_FORMATS = [
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%d-%m-%Y %H:%M:%S",
    "%m-%d-%Y %H:%M:%S",
    "%d/%m/%Y %H:%M:%S",
    "%m/%d/%Y %H:%M:%S",
    "%d-%m-%Y %H:%M",
    "%m/%d/%Y %I:%M:%S %p",
    "%Y-%m-%d",
]

_NUM_LABEL = re.compile(r"^\s*(\d+)\s*-\s*(.+?)\s*$")


@dataclass
class ConvertResult:
    source: Path
    output: Path | None
    rows: int
    mapped: dict[str, str] = field(default_factory=dict)  # csv header -> canonical field
    unmapped: list[str] = field(default_factory=list)  # csv headers not used
    missing: list[str] = field(default_factory=list)  # canonical fields not found in the csv


class ColumnMappingError(ValueError):
    pass


def _norm_header(h: str) -> str:
    return re.sub(r"[\s._\-]+", "", str(h).strip().lower())


def load_column_map(path: Path) -> tuple[dict[str, list[str]], list[str]]:
    cfg = yaml.safe_load(path.read_text(encoding="utf-8"))
    return cfg["fields"], cfg.get("required", ["incident_id", "short_description"])


def map_columns(headers: list[str], fields: dict[str, list[str]]) -> tuple[dict[str, str], list[str], list[str]]:
    """Match CSV headers to canonical fields.

    Returns (mapping csv_header -> field, unmapped headers, canonical fields with no column).
    Aliases are tried in the order listed, so the first alias wins if an export has two candidate
    columns (for example both `state` and `incident_state`).
    """
    by_norm = {}
    for h in headers:
        by_norm.setdefault(_norm_header(h), h)

    mapping: dict[str, str] = {}
    missing: list[str] = []
    for canonical, aliases in fields.items():
        for alias in aliases:
            header = by_norm.get(_norm_header(alias))
            if header is not None and header not in mapping:
                mapping[header] = canonical
                break
        else:
            missing.append(canonical)
    unmapped = [h for h in headers if h not in mapping]
    return mapping, unmapped, missing


def _read_csv(path: Path) -> pd.DataFrame:
    for enc in ("utf-8-sig", "cp1252"):
        try:
            return pd.read_csv(path, dtype=str, keep_default_na=False, encoding=enc)
        except UnicodeDecodeError:
            continue
    raise ValueError(f"Could not decode {path} as UTF-8 or Windows-1252")


def _clean(value: object) -> str | None:
    if value is None:
        return None
    s = str(value).replace("\r\n", "\n").strip()
    return s or None


def normalise_priority(value: str | None) -> tuple[str | None, str | None]:
    """'1 - Critical' -> ('P1', 'Critical'); '2' -> ('P2', 'High'); 'High' -> ('P2', 'High')."""
    if not value:
        return None, None
    m = _NUM_LABEL.match(value)
    if m:
        n = int(m.group(1))
        return f"P{n}", m.group(2)
    if value.isdigit():
        n = int(value)
        return f"P{n}", PRIORITY_LABELS.get(n)
    if re.fullmatch(r"[Pp]\d", value):
        n = int(value[1])
        return f"P{n}", PRIORITY_LABELS.get(n)
    for n, label in PRIORITY_LABELS.items():
        if value.lower() == label.lower():
            return f"P{n}", label
    return None, value


def normalise_level(value: str | None) -> str | None:
    """Impact / urgency: '1 - High' -> 'High'; '2' -> 'Medium'."""
    if not value:
        return None
    m = _NUM_LABEL.match(value)
    if m:
        return m.group(2)
    if value.isdigit():
        return IMPACT_URGENCY_LABELS.get(int(value), value)
    return value


def normalise_state(value: str | None) -> str | None:
    if not value:
        return None
    if value.isdigit():
        return STATE_CODES.get(int(value), value)
    m = _NUM_LABEL.match(value)
    if m:
        value = m.group(2)
    return KNOWN_STATES.get(value.lower(), value)


def parse_dates(values: pd.Series, tz: str) -> pd.Series:
    """Parse a column of ServiceNow date strings to tz-aware UTC timestamps."""
    non_empty = values.dropna()
    if non_empty.empty:
        return pd.Series(pd.NaT, index=values.index, dtype="datetime64[us, UTC]")
    for fmt in DATE_FORMATS:
        parsed = pd.to_datetime(values, format=fmt, errors="coerce")
        if parsed[non_empty.index].notna().all():
            break
    else:
        parsed = pd.to_datetime(values, errors="coerce", dayfirst=False)
        bad = non_empty[parsed[non_empty.index].isna()]
        if not bad.empty:
            log.warning("Unparseable dates set to null: %s", bad.head(5).tolist())
    if parsed.dt.tz is None:
        parsed = parsed.dt.tz_localize(tz, ambiguous="NaT", nonexistent="shift_forward")
    return parsed.dt.tz_convert("UTC").astype("datetime64[us, UTC]")


def normalise_frame(raw: pd.DataFrame, mapping: dict[str, str], tz: str, source_file: str, exported_at: datetime) -> pa.Table:
    df = pd.DataFrame(index=raw.index)
    for header, canonical in mapping.items():
        df[canonical] = raw[header].map(_clean)
    for name in BRONZE_SCHEMA.names:
        if name not in df.columns:
            df[name] = None

    df = df[df["incident_id"].notna()].copy()

    pr = df["priority"].map(normalise_priority)
    df["priority"] = pr.map(lambda t: t[0])
    df["priority_label"] = pr.map(lambda t: t[1])
    df["impact"] = df["impact"].map(normalise_level)
    df["urgency"] = df["urgency"].map(normalise_level)
    df["state"] = df["state"].map(normalise_state)
    for col in DATE_FIELDS:
        df[col] = parse_dates(df[col], tz)

    df["source_file"] = source_file
    df["exported_at"] = pd.Timestamp(exported_at).tz_convert("UTC")
    df["exported_at"] = df["exported_at"].astype("datetime64[us, UTC]")

    # Last occurrence wins if an export repeats an incident number.
    df = df.drop_duplicates(subset="incident_id", keep="last")
    return pa.Table.from_pandas(df[BRONZE_SCHEMA.names], schema=BRONZE_SCHEMA, preserve_index=False)


def convert_csv(path: Path, settings: Settings, *, move_processed: bool = True) -> ConvertResult:
    """Convert one ServiceNow CSV export into a bronze Parquet file."""
    fields, required = load_column_map(settings.column_map_path)
    raw = _read_csv(path)
    mapping, unmapped, missing = map_columns(list(raw.columns), fields)
    absent_required = [f for f in required if f in missing]
    if absent_required:
        raise ColumnMappingError(
            f"{path.name}: required column(s) {absent_required} not found. "
            f"Headers in file: {list(raw.columns)}. Add an alias in {settings.column_map_path.name}."
        )

    exported_at = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
    table = normalise_frame(raw, mapping, settings.source_timezone, path.name, exported_at)

    settings.bronze_dir.mkdir(parents=True, exist_ok=True)
    stamp = exported_at.strftime("%Y%m%dT%H%M%S")
    out = settings.bronze_dir / f"incidents_{stamp}_{_safe_stem(path.stem)}.parquet"
    pq.write_table(table, out)

    if move_processed:
        settings.processed_dir.mkdir(parents=True, exist_ok=True)
        shutil.move(str(path), settings.processed_dir / f"{stamp}_{path.name}")

    return ConvertResult(source=path, output=out, rows=table.num_rows, mapped=mapping, unmapped=unmapped, missing=missing)


def convert_landing(settings: Settings, *, move_processed: bool = True) -> list[ConvertResult]:
    """Convert every CSV waiting in the landing folder, oldest first."""
    settings.ensure_dirs()
    files = sorted(settings.landing_dir.glob("*.csv"), key=lambda p: p.stat().st_mtime)
    return [convert_csv(p, settings, move_processed=move_processed) for p in files]


def _safe_stem(stem: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]+", "_", stem)[:60]
