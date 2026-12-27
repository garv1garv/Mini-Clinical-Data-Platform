"""Privacy-preserving FastAPI query service with fixed filters and differencing guard."""

from __future__ import annotations

import json
import math
import random
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import duckdb
from fastapi import FastAPI, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from src.config import MAX_DIFF_LEAK, MIN_CELL_SIZE


class QueryFilters(BaseModel):
    """Strict fixed-filter schema; unknown fields are rejected."""

    model_config = ConfigDict(extra="forbid")

    diagnosis_code: str | None = Field(default=None, max_length=32)
    drug_name: str | None = Field(default=None, max_length=64)
    lab_code: str | None = Field(default=None, max_length=32)
    lab_gt: float | None = Field(default=None)
    adult_metformin_only: bool = Field(default=False)
    lab_after_first_metformin: bool = Field(default=False)
    dp_epsilon: float | None = Field(default=None, gt=0.0, le=10.0)


class QueryResponse(BaseModel):
    """Aggregate-only query response."""

    status: str
    count: int | None = None
    reason: str | None = None


def _execute_filter_tokens(con: duckdb.DuckDBPyConnection, filters: QueryFilters) -> frozenset[str]:
    """Return matching PATIENT_TOKEN set using parameterized SQL only."""
    clauses: list[str] = ["1 = 1"]
    params: list[Any] = []

    if filters.diagnosis_code is not None:
        clauses.append(
            "EXISTS (SELECT 1 FROM safe_conditions c "
            "WHERE c.PATIENT_TOKEN = p.PATIENT_TOKEN AND c.CODE = ?)"
        )
        params.append(filters.diagnosis_code.strip())

    if filters.drug_name is not None:
        clauses.append(
            "EXISTS (SELECT 1 FROM safe_medications m "
            "WHERE m.PATIENT_TOKEN = p.PATIENT_TOKEN AND m.GENERIC_NAME = ?)"
        )
        params.append(filters.drug_name.strip().lower())

    if filters.adult_metformin_only:
        clauses.append("p.IS_ADULT_AT_FIRST_METFORMIN = true")

    if filters.lab_code is not None:
        if filters.lab_after_first_metformin:
            if filters.lab_gt is not None:
                clauses.append(
                    "EXISTS (SELECT 1 FROM safe_observations o "
                    "JOIN (SELECT PATIENT_TOKEN, MIN(START_DATE) AS first_met "
                    "      FROM safe_medications WHERE IS_METFORMIN = true "
                    "      GROUP BY PATIENT_TOKEN) fm ON o.PATIENT_TOKEN = fm.PATIENT_TOKEN "
                    "WHERE o.PATIENT_TOKEN = p.PATIENT_TOKEN AND o.CODE = ? "
                    "AND o.VALUE_NUM > ? AND o.OBS_DATE > fm.first_met)"
                )
                params.extend([filters.lab_code.strip(), filters.lab_gt])
            else:
                clauses.append(
                    "EXISTS (SELECT 1 FROM safe_observations o "
                    "JOIN (SELECT PATIENT_TOKEN, MIN(START_DATE) AS first_met "
                    "      FROM safe_medications WHERE IS_METFORMIN = true "
                    "      GROUP BY PATIENT_TOKEN) fm ON o.PATIENT_TOKEN = fm.PATIENT_TOKEN "
                    "WHERE o.PATIENT_TOKEN = p.PATIENT_TOKEN AND o.CODE = ? "
                    "AND o.OBS_DATE > fm.first_met)"
                )
                params.append(filters.lab_code.strip())
        elif filters.lab_gt is not None:
            clauses.append(
                "EXISTS (SELECT 1 FROM safe_observations o "
                "WHERE o.PATIENT_TOKEN = p.PATIENT_TOKEN AND o.CODE = ? AND o.VALUE_NUM > ?)"
            )
            params.extend([filters.lab_code.strip(), filters.lab_gt])
        else:
            clauses.append(
                "EXISTS (SELECT 1 FROM safe_observations o "
                "WHERE o.PATIENT_TOKEN = p.PATIENT_TOKEN AND o.CODE = ?)"
            )
            params.append(filters.lab_code.strip())

    where_sql = " AND ".join(clauses)
    rows = con.execute(
        f"SELECT p.PATIENT_TOKEN FROM safe_patients p WHERE {where_sql}",
        params,
    ).fetchall()
    return frozenset(str(r[0]) for r in rows)


def _write_audit(
    audit_path: Path | None,
    filters: QueryFilters,
    outcome: str,
    count: int | None,
) -> None:
    """Append a PII-free audit entry for every query request."""
    if audit_path is None:
        return
    entry = {
        "timestamp": datetime.now(UTC).isoformat(),
        "filters": filters.model_dump(),
        "outcome": outcome,
        "count": count,
    }
    audit_path.parent.mkdir(parents=True, exist_ok=True)
    with audit_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry) + "\n")


def create_app(
    con: duckdb.DuckDBPyConnection,
    audit_path: Path | None = None,
) -> FastAPI:
    """Create a FastAPI app bound to a DuckDB connection containing safe_* tables."""
    app = FastAPI(title="Mini Clinical Data Platform Query API", version="1.0.0")
    answered_sets: list[frozenset[str]] = []

    @app.middleware("http")
    async def add_security_headers(request: Request, call_next: Any) -> Response:
        response: Response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/query/count", response_model=QueryResponse)
    def query_count(filters: QueryFilters) -> QueryResponse:
        if filters.lab_gt is not None and not math.isfinite(filters.lab_gt):
            raise HTTPException(
                status_code=422,
                detail="lab_gt must be a finite number.",
            )
        if (
            filters.lab_gt is not None
            and filters.lab_code is None
        ):
            raise HTTPException(
                status_code=422,
                detail="lab_gt requires lab_code to be specified.",
            )

        tokens = _execute_filter_tokens(con, filters)
        count = len(tokens)

        # Identical response for 0 and 1..9 so zero-count probing cannot distinguish them.
        if count < MIN_CELL_SIZE:
            _write_audit(audit_path, filters, "suppressed_small_cell", None)
            return QueryResponse(
                status="suppressed",
                count=None,
                reason="count_under_10_or_zero",
            )

        # Pairwise differencing guard: refuse if symmetric difference is 1..9.
        for prev in answered_sets:
            diff = len(tokens.symmetric_difference(prev))
            if 1 <= diff <= MAX_DIFF_LEAK:
                _write_audit(audit_path, filters, "refused_differencing_guard", None)
                return QueryResponse(
                    status="refused",
                    count=None,
                    reason="differencing_guard",
                )

        answered_sets.append(tokens)
        out_count = count
        if filters.dp_epsilon is not None:
            # Laplace mechanism (sensitivity = 1 for patient counts) for optional formal DP.
            scale = 1.0 / filters.dp_epsilon
            u = random.SystemRandom().uniform(-0.5, 0.5)
            noise = -scale * math.copysign(1.0, u) * math.log(1.0 - 2.0 * abs(u))
            out_count = max(MIN_CELL_SIZE, round(count + noise))
        _write_audit(audit_path, filters, "allowed", out_count)
        return QueryResponse(status="allowed", count=out_count, reason=None)

    return app
