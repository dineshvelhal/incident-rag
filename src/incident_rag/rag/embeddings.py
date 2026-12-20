"""Local sentence-transformers embeddings behind LangChain's `Embeddings` interface.

Any other LangChain `Embeddings` implementation can be passed to the indexer and retriever instead;
vectors are L2-normalised here so cosine similarity is a plain dot product downstream.
"""

from __future__ import annotations

import logging
import os
import threading
from functools import lru_cache

import numpy as np
from langchain_core.embeddings import Embeddings


# Quieten Hugging Face Hub notices that are irrelevant for a public model on Windows.
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
logging.getLogger("huggingface_hub").setLevel(logging.ERROR)


class LocalEmbeddings(Embeddings):
    def __init__(self, model_name: str, batch_size: int = 32):
        self.model_name = model_name
        self.batch_size = batch_size
        self._model = None
        self._lock = threading.Lock()

    @property
    def model(self):
        with self._lock:  # the agent may run several searches at once; load the model only once
            if self._model is None:
                from sentence_transformers import SentenceTransformer  # heavy import, done lazily

                self._model = SentenceTransformer(self.model_name, device="cpu")
            return self._model

    def _encode(self, texts: list[str]) -> np.ndarray:
        return self.model.encode(
            texts, batch_size=self.batch_size, normalize_embeddings=True, convert_to_numpy=True, show_progress_bar=False
        ).astype(np.float32)

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return self._encode(texts).tolist() if texts else []

    def embed_query(self, text: str) -> list[float]:
        return self._encode([text])[0].tolist()


@lru_cache(maxsize=4)
def get_embedder(model_name: str) -> LocalEmbeddings:
    return LocalEmbeddings(model_name)


def model_id(embedder: Embeddings) -> str:
    """Identifier stored next to each vector, so a model change triggers a full re-embed."""
    return getattr(embedder, "model_name", type(embedder).__name__)
