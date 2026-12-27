"""Load raw CSV files into DuckDB with strict schema checks and zero silent drops."""

from __future__ import annotations

import csv
import hashlib
from dataclasses import dataclass
from pathlib import Path

import duckdb

from src.config import EXPECTED_COLUMNS
from src.db_utils import scalar_int

REQUIRED_KEY_COLUMNS: dict[str, tuple[str, ...]] = {
    "patients.csv": ("Id", "BIRTHDATE"),
    "conditions.csv": ("PATIENT", "START", "CODE"),
    "medications.csv": ("PATIENT", "START", "CODE", "DESCRIPTION"),
    "observations.csv": ("PATIENT", "DATE", "CODE", "VALUE"),
}


@dataclass(frozen=True)
class IngestStats:
    """Per-file counts and SHA-256 hash recorded during ingestion."""

    file_name: str
    sha256: str
    input_rows: int
    kept_rows: int
    rejected_rows: int


def sha256_file(path: Path) -> str:
    """Compute SHA-256 hex digest of a file without loading it fully into memory."""
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def validate_csv_header(path: Path, expected: tuple[str, ...]) -> None:
    """Fail loudly if required CSV file is missing or its header does not match exactly."""
    if not path.is_file():
        raise FileNotFoundError(f"Missing required input file: {path.name}")
    with path.open("r", encoding="utf-8", newline="") as fh:
        reader = csv.reader(fh)
        header = next(reader, None)
    if header is None:
        raise ValueError(f"Input file is empty: {path.name}")
    if tuple(header) != expected:
        raise ValueError(
            f"Schema mismatch in {path.name}: expected {list(expected)}, got {header}"
        )


def init_rejects_table(con: duckdb.DuckDBPyConnection) -> None:
    """Create the PII-free rejects audit table."""
    con.execute(
        """
        CREATE OR REPLACE TABLE rejects (
            file_name VARCHAR NOT NULL,
            row_number BIGINT NOT NULL,
            reason_code VARCHAR NOT NULL,
            stage VARCHAR NOT NULL
        )
        """
    )


def ingest_all(con: duckdb.DuckDBPyConnection, data_dir: Path) -> list[IngestStats]:
    """Validate and load all four CSVs into DuckDB raw tables."""
    init_rejects_table(con)
    stats: list[IngestStats] = []

    for file_name, expected_cols in EXPECTED_COLUMNS.items():
        path = data_dir / file_name
        validate_csv_header(path, expected_cols)
        file_hash = sha256_file(path)
        table_stem = file_name.removesuffix(".csv")
        staging_table = f"staging_{table_stem}"
        raw_table = f"raw_{table_stem}"

        # Load all columns as VARCHAR with explicit schema so malformed values are never coerced.
        col_spec = ", ".join(f"'{col}': 'VARCHAR'" for col in expected_cols)
        con.execute(
            f"""
            CREATE OR REPLACE TABLE {staging_table} AS
            SELECT
                row_number() OVER () AS source_row_num,
                *
            FROM read_csv(
                ?,
                header = true,
                auto_detect = false,
                strict_mode = true,
                nullstr = '',
                columns = {{{col_spec}}}
            )
            """,
            [str(path)],
        )

        # Normalize empty/whitespace-only strings in key columns as blank.
        key_cols = REQUIRED_KEY_COLUMNS[file_name]
        blank_pred = " OR ".join(
            f'({col} IS NULL OR trim("{col}") = \'\')' for col in key_cols
        )

        con.execute(
            f"""
            INSERT INTO rejects (file_name, row_number, reason_code, stage)
            SELECT ?, source_row_num, 'BLANK_KEY_FIELD', 'ingest'
            FROM {staging_table}
            WHERE {blank_pred}
            """,
            [file_name],
        )

        con.execute(
            f"""
            CREATE OR REPLACE TABLE {raw_table} AS
            SELECT *
            FROM {staging_table}
            WHERE NOT ({blank_pred})
            """
        )

        input_rows = scalar_int(con, f"SELECT COUNT(*) FROM {staging_table}")
        kept_rows = scalar_int(con, f"SELECT COUNT(*) FROM {raw_table}")
        rejected_rows = scalar_int(
            con,
            "SELECT COUNT(*) FROM rejects WHERE file_name = ? AND stage = 'ingest'",
            [file_name],
        )
        con.execute(f"DROP TABLE {staging_table}")

        if input_rows != kept_rows + rejected_rows:
            raise AssertionError(
                f"Ingest invariant failed for {file_name}: "
                f"{input_rows} != {kept_rows} + {rejected_rows}"
            )

        stats.append(
            IngestStats(
                file_name=file_name,
                sha256=file_hash,
                input_rows=input_rows,
                kept_rows=kept_rows,
                rejected_rows=rejected_rows,
            )
        )

    return stats
