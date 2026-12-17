"""Hybrid retrieval over the gold Delta table: dense vectors + BM25, fused with reciprocal rank fusion.

The whole gold table is held in memory (numpy matrix + BM25 index), rebuilt only when the Delta
version changes. For tens of thousands of chunks this is fast enough; beyond that, replace
`ChunkIndex` with an ANN index (LanceDB, FAISS, ...) and keep the same `search` contract.
"""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

import numpy as np
import pandas as pd
from deltalake import DeltaTable
from langchain_core.callbacks import CallbackManagerForRetrieverRun
from langchain_core.documents import Document
from langchain_core.embeddings import Embeddings
from langchain_core.retrievers import BaseRetriever
from pydantic import ConfigDict, Field
from rank_bm25 import BM25Okapi

from incident_rag.config import Settings

_TOKEN = re.compile(r"[a-z0-9][a-z0-9_\-.]*[a-z0-9]|[a-z0-9]")


def tokenize(text: str) -> list[str]:
    return _TOKEN.findall((text or "").lower())


@dataclass
class SearchFilters:
    ci: str | None = None  # substring match on cmdb_ci or business_service
    priority: str | None = None  # P1..P5 (or 1..5)
    state: str | None = None
    category: str | None = None
    assignment_group: str | None = None
    date_from: str | None = None  # ISO date, inclusive, on opened_at
    date_to: str | None = None  # ISO date, inclusive

    def mask(self, df: pd.DataFrame) -> np.ndarray:
        m = np.ones(len(df), dtype=bool)

        def contains(col: str, val: str) -> np.ndarray:
            return df[col].fillna("").str.contains(val, case=False, regex=False).to_numpy()

        if self.ci:
            m &= contains("cmdb_ci", self.ci) | contains("business_service", self.ci)
        if self.priority:
            p = self.priority.upper()
            p = p if p.startswith("P") else f"P{p}"
            m &= (df["priority"].fillna("").str.upper() == p).to_numpy()
        if self.state:
            m &= (df["state"].fillna("").str.lower() == self.state.lower()).to_numpy()
        if self.category:
            m &= contains("category", self.category)
        if self.assignment_group:
            m &= contains("assignment_group", self.assignment_group)
        if self.date_from:
            m &= (df["opened_at"] >= _ts(self.date_from)).fillna(False).to_numpy()
        if self.date_to:
            m &= (df["opened_at"] < _ts(self.date_to) + pd.Timedelta(days=1)).fillna(False).to_numpy()
        return m


def _ts(s: str) -> pd.Timestamp:
    t = pd.Timestamp(s)
    return t.tz_localize(timezone.utc) if t.tzinfo is None else t.tz_convert(timezone.utc)


class ChunkIndex:
    """Immutable in-memory snapshot of one gold-table version."""

    def __init__(self, df: pd.DataFrame, version: int):
        self.version = version
        self.df = df.drop(columns=["embedding"]).reset_index(drop=True)
        if len(df):
            self.matrix = np.vstack(df["embedding"].to_numpy()).astype(np.float32)
        else:
            self.matrix = np.zeros((0, 1), dtype=np.float32)
        corpus = [tokenize(t) for t in self.df["chunk_text"]]
        self.bm25 = BM25Okapi(corpus) if corpus else None

    def __len__(self) -> int:
        return len(self.df)


@dataclass
class Hit:
    incident_id: str
    chunk_id: str
    score: float
    similarity: float | None  # cosine similarity of the best chunk to the query (or to the source incident)
    vector_rank: int | None
    keyword_rank: int | None
    text: str
    metadata: dict[str, Any]

    def to_dict(self, max_chars: int = 1200) -> dict[str, Any]:
        text = self.text if len(self.text) <= max_chars else self.text[:max_chars] + " ..."
        out = {"incident_id": self.incident_id, "relevance": round(self.score, 4)}
        if self.similarity is not None:
            out["cosine_similarity"] = round(self.similarity, 3)
        return out | self.metadata | {"text": text}


class IncidentSearch:
    """Loads the gold table, keeps it fresh, and answers hybrid queries."""

    def __init__(self, settings: Settings, embedder: Embeddings):
        self.settings = settings
        self.embedder = embedder
        self._index: ChunkIndex | None = None
        self._lock = threading.Lock()

    # -- index lifecycle ---------------------------------------------------------------------------
    def index(self) -> ChunkIndex:
        path = str(self.settings.gold_path)
        if not DeltaTable.is_deltatable(path):
            raise FileNotFoundError("The search index is empty. Upload a ServiceNow CSV export and run the pipeline.")
        with self._lock:
            dt = DeltaTable(path)
            if self._index is None or self._index.version != dt.version():
                self._index = ChunkIndex(dt.to_pandas(engine="datafusion"), dt.version())
            return self._index

    # -- queries -----------------------------------------------------------------------------------
    def search(self, query: str, filters: SearchFilters | None = None, k: int | None = None) -> list[Hit]:
        k = k or self.settings.default_k
        idx = self.index()
        if not len(idx):
            return []
        allowed = (filters or SearchFilters()).mask(idx.df)
        if not allowed.any():
            return []
        pool = self.settings.candidate_pool

        # Dense ranking (cosine == dot product on normalised vectors)
        q = np.asarray(self.embedder.embed_query(query), dtype=np.float32)
        dense = idx.matrix @ q
        dense[~allowed] = -np.inf
        dense_order = [i for i in np.argsort(-dense)[:pool] if allowed[i]]

        # Keyword ranking
        kw_order: list[int] = []
        if idx.bm25 is not None:
            tokens = tokenize(query)
            if tokens:
                bm = np.asarray(idx.bm25.get_scores(tokens))
                bm[~allowed] = -np.inf
                kw_order = [i for i in np.argsort(-bm)[:pool] if allowed[i] and bm[i] > 0]

        fused = self._rrf(dense_order, kw_order)
        return self._collapse(idx, fused, dense_order, kw_order, k, dense)

    def similar_to(self, incident_id: str, k: int | None = None) -> list[Hit]:
        """Incidents whose chunks are nearest to the mean embedding of `incident_id`."""
        k = k or self.settings.default_k
        idx = self.index()
        own = (idx.df["incident_id"].str.upper() == incident_id.strip().upper()).to_numpy()
        if not own.any():
            raise KeyError(incident_id)
        centroid = idx.matrix[own].mean(axis=0)
        centroid /= np.linalg.norm(centroid) or 1.0
        scores = idx.matrix @ centroid
        scores[own] = -np.inf
        order = [int(i) for i in np.argsort(-scores) if np.isfinite(scores[i])]
        fused = [(i, float(scores[i])) for i in order]
        return self._collapse(idx, fused, order, [], k, scores)

    # -- helpers -----------------------------------------------------------------------------------
    def _rrf(self, dense: list[int], keyword: list[int]) -> list[tuple[int, float]]:
        c = self.settings.rrf_k
        scores: dict[int, float] = {}
        for ranking in (dense, keyword):
            for rank, i in enumerate(ranking):
                scores[int(i)] = scores.get(int(i), 0.0) + 1.0 / (c + rank + 1)
        return sorted(scores.items(), key=lambda kv: kv[1], reverse=True)

    @staticmethod
    def _collapse(
        idx: ChunkIndex, ranked: list[tuple[int, float]], dense: list[int], keyword: list[int], k: int, cosine: np.ndarray
    ) -> list[Hit]:
        """Keep the best chunk per incident, in fused order."""
        d_rank = {int(i): r + 1 for r, i in enumerate(dense)}
        k_rank = {int(i): r + 1 for r, i in enumerate(keyword)}
        seen: set[str] = set()
        hits: list[Hit] = []
        for i, score in ranked:
            row = idx.df.iloc[i]
            iid = row["incident_id"]
            if iid in seen:
                continue
            seen.add(iid)
            meta = {
                c: (_iso(row[c]) if c == "opened_at" else row[c])
                for c in ("short_description", "priority", "state", "cmdb_ci", "business_service", "category", "assignment_group", "opened_at")
                if row.get(c) is not None and not (isinstance(row[c], float) and np.isnan(row[c]))
            }
            sim = float(cosine[i]) if np.isfinite(cosine[i]) else None
            hits.append(Hit(iid, row["chunk_id"], score, sim, d_rank.get(i), k_rank.get(i), row["chunk_text"], meta))
            if len(hits) >= k:
                break
        return hits


def _iso(v: Any) -> str | None:
    if v is None or (isinstance(v, float) and np.isnan(v)) or v is pd.NaT:
        return None
    if isinstance(v, (pd.Timestamp, datetime)):
        return v.isoformat()
    return str(v)


class HybridDeltaRetriever(BaseRetriever):
    """LangChain retriever wrapper, for use in plain LCEL chains (`retriever | prompt | llm`)."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    search_engine: IncidentSearch
    k: int = 5
    filters: SearchFilters = Field(default_factory=SearchFilters)

    def _get_relevant_documents(self, query: str, *, run_manager: CallbackManagerForRetrieverRun) -> list[Document]:
        return [
            Document(page_content=h.text, metadata={"incident_id": h.incident_id, "chunk_id": h.chunk_id, "score": h.score, **h.metadata})
            for h in self.search_engine.search(query, self.filters, self.k)
        ]
