from __future__ import annotations

import hashlib
import re
import shutil
from pathlib import Path

import numpy as np
import pytest
from langchain_core.embeddings import Embeddings

from incident_rag.config import PROJECT_ROOT, Settings

FIXTURE_CSV = Path(__file__).parent / "fixtures" / "sn_incidents_sample.csv"


class FakeEmbeddings(Embeddings):
    """Deterministic hashed bag-of-words vectors: offline, fast, and similar texts stay similar."""

    model_name = "fake-hash-bow"

    def __init__(self, dim: int = 512):
        self.dim = dim

    def _vec(self, text: str) -> list[float]:
        v = np.zeros(self.dim, dtype=np.float32)
        for tok in re.findall(r"[a-z0-9]+", text.lower()):
            v[int(hashlib.md5(tok.encode()).hexdigest(), 16) % self.dim] += 1.0
        n = np.linalg.norm(v)
        return (v / n if n else v).tolist()

    def embed_documents(self, texts):
        return [self._vec(t) for t in texts]

    def embed_query(self, text):
        return self._vec(text)


@pytest.fixture
def settings(tmp_path) -> Settings:
    s = Settings(data_dir=tmp_path / "data", column_map_path=PROJECT_ROOT / "config" / "column_map.yaml", source_timezone="UTC", kb_opened_before=None, kb_closed_only=False)
    s.ensure_dirs()
    return s


@pytest.fixture
def embedder() -> FakeEmbeddings:
    return FakeEmbeddings()


@pytest.fixture
def landed_csv(settings) -> Path:
    dest = settings.landing_dir / FIXTURE_CSV.name
    shutil.copy(FIXTURE_CSV, dest)
    return dest


@pytest.fixture
def loaded(settings, embedder, landed_csv):
    """Fixture data converted, ingested and indexed."""
    from incident_rag.pipeline import run_pipeline

    run_pipeline(settings, embedder)
    return settings
