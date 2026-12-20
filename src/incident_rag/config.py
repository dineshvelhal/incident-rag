"""Central configuration, read from environment variables and an optional `.env` file.

Every setting can be overridden with an env var of the same name prefixed `INCIDENT_RAG_`
(for example `INCIDENT_RAG_EFFORT=high`), except `ANTHROPIC_API_KEY`, which keeps its standard name.
"""

from __future__ import annotations

from datetime import date
from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv
from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]

# Put .env values (ANTHROPIC_API_KEY in particular) into the process environment, where the
# Anthropic SDK looks for them. Real environment variables win over the file.
load_dotenv(PROJECT_ROOT / ".env", override=False)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="INCIDENT_RAG_",
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # --- Storage -------------------------------------------------------------------------------
    data_dir: Path = Field(default=PROJECT_ROOT / "data")
    column_map_path: Path = Field(default=PROJECT_ROOT / "config" / "column_map.yaml")
    # ServiceNow exports dates in the exporting user's time zone, with no offset in the value.
    # Set this to that zone (IANA name, e.g. "Asia/Kolkata") so timestamps are stored correctly in UTC.
    source_timezone: str = "UTC"

    # --- Knowledge base limits -------------------------------------------------------------------
    # Incidents that break these rules never reach silver, so neither search nor statistics see them.
    kb_opened_before: date | None = None  # only incidents opened before this date (UTC)
    kb_closed_only: bool = False  # only Resolved and Closed incidents

    # --- ServiceNow REST API -------------------------------------------------------------------
    sn_instance_url: str = ""  # https://<instance>.service-now.com
    sn_username: str = ""
    sn_password: SecretStr = SecretStr("")

    # --- Embeddings & retrieval ----------------------------------------------------------------
    embedding_model: str = "sentence-transformers/all-MiniLM-L6-v2"
    chunk_size: int = 1000
    chunk_overlap: int = 150
    default_k: int = 5
    rrf_k: int = 60  # reciprocal-rank-fusion constant
    candidate_pool: int = 50  # how many hits each of vector / BM25 contributes before fusion

    # --- LLM -----------------------------------------------------------------------------------
    llm_model: str = "claude-opus-5-5"
    effort: str = "medium"  # low | medium | high | xhigh | max
    max_tokens: int = 64000
    enable_fallbacks: bool = True

    @field_validator("data_dir", "column_map_path")
    @classmethod
    def _from_project_root(cls, v: Path) -> Path:
        """`./data` means the project's data folder, whichever folder the app or CLI is started from."""
        return (PROJECT_ROOT / v).resolve()  # an absolute path stays as it is

    # Derived paths ------------------------------------------------------------------------------
    @property
    def landing_dir(self) -> Path:
        return self.data_dir / "landing"

    @property
    def processed_dir(self) -> Path:
        return self.landing_dir / "processed"

    @property
    def bronze_dir(self) -> Path:
        return self.data_dir / "raw"

    @property
    def silver_path(self) -> Path:
        return self.data_dir / "delta" / "incidents"

    @property
    def gold_path(self) -> Path:
        return self.data_dir / "delta" / "incident_chunks"

    def ensure_dirs(self) -> None:
        for d in (self.landing_dir, self.processed_dir, self.bronze_dir, self.silver_path.parent):
            d.mkdir(parents=True, exist_ok=True)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
