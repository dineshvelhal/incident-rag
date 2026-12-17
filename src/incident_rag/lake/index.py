"""Silver incidents -> gold chunk table with embeddings (incremental).

For every incident the full document text is rebuilt and hashed. An incident is (re)embedded only
when its hash or the embedding model differs from what the gold table holds. Its old chunks are
deleted and the new ones appended; incidents that vanished from silver lose their chunks.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

import pyarrow as pa
from deltalake import DeltaTable, write_deltalake
from langchain_core.embeddings import Embeddings
from langchain_text_splitters import RecursiveCharacterTextSplitter

from incident_rag.config import Settings
from incident_rag.lake.document import build_document, content_hash
from incident_rag.lake.schema import GOLD_SCHEMA
from incident_rag.rag.embeddings import model_id

log = logging.getLogger(__name__)

META_COLUMNS = ["short_description", "cmdb_ci", "business_service", "priority", "state", "category", "assignment_group", "opened_at"]


@dataclass
class IndexResult:
    incidents_total: int
    embedded: int  # incidents (re)embedded this run
    removed: int  # incidents whose chunks were deleted because they left silver
    chunks_written: int
    version: int | None


def _sql_in(ids: list[str]) -> str:
    return ", ".join("'" + i.replace("'", "''") + "'" for i in ids)


def existing_hashes(gold_path: str) -> dict[str, tuple[str, str]]:
    """incident_id -> (content_hash, embedding_model) currently in gold."""
    if not DeltaTable.is_deltatable(gold_path):
        return {}
    t = DeltaTable(gold_path).to_pyarrow_table(engine="datafusion", columns=["incident_id", "content_hash", "embedding_model"])
    return {r["incident_id"]: (r["content_hash"], r["embedding_model"]) for r in t.to_pylist()}


def build_index(settings: Settings, embedder: Embeddings, *, full: bool = False) -> IndexResult:
    silver_path, gold_path = str(settings.silver_path), str(settings.gold_path)
    if not DeltaTable.is_deltatable(silver_path):
        raise FileNotFoundError(f"Silver table not found at {silver_path}. Run ingest first.")

    rows = DeltaTable(silver_path).to_pyarrow_table(engine="datafusion").to_pylist()
    current = {} if full else existing_hashes(gold_path)
    emb_model = model_id(embedder)

    docs = {r["incident_id"]: build_document(r) for r in rows}
    hashes = {iid: content_hash(text) for iid, text in docs.items()}
    changed = [r for r in rows if current.get(r["incident_id"]) != (hashes[r["incident_id"]], emb_model)]
    removed = sorted(set(current) - set(docs))

    splitter = RecursiveCharacterTextSplitter(chunk_size=settings.chunk_size, chunk_overlap=settings.chunk_overlap)
    records: list[dict] = []
    for r in changed:
        iid = r["incident_id"]
        for i, chunk in enumerate(splitter.split_text(docs[iid])):
            # Every chunk after the first repeats the header line so it stays self-describing.
            if i > 0:
                chunk = docs[iid].split("\n", 1)[0] + "\n" + chunk
            records.append(
                {"chunk_id": f"{iid}#{i}", "incident_id": iid, "chunk_index": i, "chunk_text": chunk}
                | {c: r.get(c) for c in META_COLUMNS}
                | {"content_hash": hashes[iid], "embedding_model": emb_model}
            )

    if records:
        vectors = embedder.embed_documents([rec["chunk_text"] for rec in records])
        for rec, vec in zip(records, vectors):
            rec["embedding"] = vec

    stale = sorted({r["incident_id"] for r in changed} | set(removed))
    if DeltaTable.is_deltatable(gold_path):
        if full:
            mode = "overwrite"
        else:
            mode = "append"
            if stale:
                DeltaTable(gold_path).delete(f"incident_id IN ({_sql_in(stale)})")
    else:
        mode = "overwrite"

    if records or mode == "overwrite":
        table = pa.Table.from_pylist(records, schema=GOLD_SCHEMA)
        write_deltalake(gold_path, table, mode=mode, name="incident_chunks", description="Incident chunks + embeddings (gold)")

    version = DeltaTable(gold_path).version() if DeltaTable.is_deltatable(gold_path) else None
    log.info("Indexed %d incidents (%d chunks), removed %d", len(changed), len(records), len(removed))
    return IndexResult(len(rows), len(changed), len(removed), len(records), version)
