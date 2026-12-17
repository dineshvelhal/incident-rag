"""How an incident row becomes the text that is chunked, embedded and shown to the LLM."""

from __future__ import annotations

import hashlib
from typing import Any, Mapping


def _fmt(v: Any) -> str:
    if v is None:
        return ""
    try:
        import pandas as pd

        if pd.isna(v):
            return ""
    except (TypeError, ValueError):
        pass
    return str(v).strip()


def build_document(row: Mapping[str, Any]) -> str:
    """Render one incident as a compact, labelled text document.

    The header line carries the key metadata so that keyword search (BM25) can match on CI names,
    priorities and states, and so every chunk the LLM sees says which incident it came from.
    """
    header = " | ".join(
        x
        for x in (
            _fmt(row.get("incident_id")),
            _fmt(row.get("priority")),
            _fmt(row.get("state")),
            _fmt(row.get("cmdb_ci")),
            _fmt(row.get("business_service")),
            _fmt(row.get("category")),
            _fmt(row.get("subcategory")),
            _fmt(row.get("assignment_group")),
        )
        if x
    )
    sections = [
        ("Summary", row.get("short_description")),
        ("Description", row.get("description")),
        ("Resolution code", row.get("close_code")),
        ("Resolution notes", row.get("close_notes")),
        ("Work notes", row.get("work_notes")),
        ("Comments", row.get("comments")),
    ]
    body = "\n".join(f"{label}: {_fmt(val)}" for label, val in sections if _fmt(val))
    return f"[{header}]\n{body}"


def content_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
