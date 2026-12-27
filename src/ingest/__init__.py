"""Ingestion module: strict schema validation and raw CSV loading into DuckDB."""

from src.ingest.loader import IngestStats, ingest_all

__all__ = ["IngestStats", "ingest_all"]
