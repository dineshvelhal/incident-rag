"""convert -> ingest -> index, as one call. Used by the CLI and the Load data page of the app."""

from __future__ import annotations

from dataclasses import dataclass, field

from langchain_core.embeddings import Embeddings

from incident_rag.config import Settings
from incident_rag.lake.index import IndexResult, build_index
from incident_rag.lake.ingest import IngestResult, ingest
from incident_rag.sources.servicenow_csv import ConvertResult, convert_landing


@dataclass
class PipelineResult:
    converted: list[ConvertResult] = field(default_factory=list)
    ingested: IngestResult | None = None
    indexed: IndexResult | None = None

    def summary_lines(self) -> list[str]:
        lines = []
        for c in self.converted:
            lines.append(f"convert  {c.source.name}: {c.rows} incidents -> {c.output.name if c.output else '-'}")
            if c.unmapped:
                lines.append(f"         ignored columns: {', '.join(c.unmapped)}")
            if c.missing:
                lines.append(f"         not in export:   {', '.join(c.missing)}")
        if not self.converted:
            lines.append("convert  no new CSV files in data/landing")
        if self.ingested:
            i = self.ingested
            lines.append(f"ingest   {i.source_rows} incidents from {i.files} file(s): {i.inserted} inserted, {i.updated} updated (silver v{i.version})")
            if i.excluded:
                lines.append(f"         kept out by knowledge base limits: {i.excluded}")
        if self.indexed:
            x = self.indexed
            lines.append(
                f"index    {x.embedded} of {x.incidents_total} incidents embedded ({x.chunks_written} chunks), "
                f"{x.removed} removed (gold v{x.version})"
            )
        return lines


def run_pipeline(settings: Settings, embedder: Embeddings, *, full_reindex: bool = False, move_processed: bool = True) -> PipelineResult:
    settings.ensure_dirs()
    result = PipelineResult()
    result.converted = convert_landing(settings, move_processed=move_processed)
    result.ingested = ingest(settings)
    if result.ingested.version is not None:
        result.indexed = build_index(settings, embedder, full=full_reindex)
    return result
