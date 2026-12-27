"""Shared DuckDB utility helpers."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import duckdb


def scalar_int(
    con: duckdb.DuckDBPyConnection,
    sql: str,
    params: Sequence[Any] | None = None,
) -> int:
    """Execute a query expected to return a single integer scalar."""
    row = con.execute(sql, params).fetchone() if params is not None else con.execute(sql).fetchone()
    if row is None or row[0] is None:
        raise RuntimeError(f"Expected scalar integer result for query: {sql}")
    return int(row[0])
