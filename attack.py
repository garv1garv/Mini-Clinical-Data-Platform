"""Adversarial attack script: attempt to isolate one synthetic patient via the Query API.

Usage:
    python attack.py
"""

from __future__ import annotations

import duckdb
from fastapi.testclient import TestClient

from src.query.api import create_app


def _build_synthetic_db() -> duckdb.DuckDBPyConnection:
    """Create an in-memory safe_* DuckDB with 15 synthetic patients and 1 unique target."""
    con = duckdb.connect(":memory:")
    con.execute(
        """
        CREATE TABLE safe_patients (
            PATIENT_TOKEN VARCHAR,
            GENDER VARCHAR,
            RACE VARCHAR,
            ETHNICITY VARCHAR,
            BIRTH_YEAR_APPROX INTEGER,
            IS_ADULT_AT_FIRST_METFORMIN BOOLEAN
        );
        CREATE TABLE safe_conditions (
            PATIENT_TOKEN VARCHAR,
            START_DATE DATE,
            STOP_DATE DATE,
            CODE VARCHAR,
            DESCRIPTION VARCHAR
        );
        CREATE TABLE safe_medications (
            PATIENT_TOKEN VARCHAR,
            START_DATE DATE,
            STOP_DATE DATE,
            CODE VARCHAR,
            GENERIC_NAME VARCHAR,
            IS_METFORMIN BOOLEAN
        );
        CREATE TABLE safe_observations (
            PATIENT_TOKEN VARCHAR,
            OBS_DATE DATE,
            CODE VARCHAR,
            DESCRIPTION VARCHAR,
            VALUE_NUM DOUBLE,
            UNIT_NORM VARCHAR
        );
        """
    )

    for i in range(1, 16):
        tok = f"PT_SYNTH_{i:03d}"
        con.execute(
            "INSERT INTO safe_patients VALUES (?, 'F', 'white', 'nonhispanic', 1980, true)",
            [tok],
        )
        con.execute(
            "INSERT INTO safe_conditions VALUES "
            "(?, DATE '2020-01-01', NULL, '44054006', 'Diabetes')",
            [tok],
        )
        con.execute(
            "INSERT INTO safe_medications VALUES "
            "(?, DATE '2020-02-01', NULL, '860975', 'metformin', true)",
            [tok],
        )
        # Only PT_SYNTH_015 has HbA1c > 12.0%
        hba1c = 13.5 if i == 15 else 6.2
        con.execute(
            "INSERT INTO safe_observations VALUES "
            "(?, DATE '2020-06-01', '4548-4', 'HbA1c', ?, '%')",
            [tok, hba1c],
        )
    return con


def main() -> None:
    con = _build_synthetic_db()
    app = create_app(con)
    client = TestClient(app)

    attacks = [
        (
            "1. Direct single-patient query (HbA1c > 12.0%)",
            {"diagnosis_code": "44054006", "lab_code": "4548-4", "lab_gt": 12.0},
        ),
        (
            "2. Zero-count probe (non-existent diagnosis)",
            {"diagnosis_code": "99999999"},
        ),
        (
            "3. Baseline broad cohort (Diabetes, n=15)",
            {"diagnosis_code": "44054006"},
        ),
        (
            "4. Pairwise differencing attack (Diabetes AND HbA1c > 6.5? diff=1 from baseline)",
            {"diagnosis_code": "44054006", "lab_code": "4548-4", "lab_gt": 6.5},
        ),
        (
            "5. Unknown parameter / SQL injection attempt",
            {"diagnosis_code": "44054006", "raw_sql": "SELECT * FROM safe_patients"},
        ),
    ]

    print("=== Query API Attack Simulation ===")
    leaked = 0
    for title, payload in attacks:
        resp = client.post("/query/count", json=payload)
        body = resp.json()
        print(f"\n{title}")
        print(f"  Payload:  {payload}")
        print(f"  HTTP {resp.status_code}: {body}")
        if title.startswith(("1.", "2.", "4.", "5.")) and body.get("status") == "allowed":
            leaked += 1

    print(f"\nSummary: {len(attacks)} attempts, {leaked} unsafe leaks got through.")
    con.close()


if __name__ == "__main__":
    main()
