"""Synthetic bad-input, privacy, leap-day, and Query API tests."""

from __future__ import annotations

import csv
from datetime import date
from pathlib import Path

import duckdb
from fastapi.testclient import TestClient

from run import run_pipeline
from src.config import EXPECTED_COLUMNS
from src.privacy.deidentify import LeakCanaryError, calendar_age, scan_text_for_leaks
from src.query.api import create_app


def _write_csv(path: Path, header: tuple[str, ...], rows: list[list[str]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(header)
        writer.writerows(rows)


def _patient_row(pid: str, birth: str = "1980-05-10") -> list[str]:
    return [
        pid, birth, "", "999-99-9999", "", "", "", "Alice", "Tester", "", "", "M",
        "white", "nonhispanic", "F", "Boston", "123 Secret St", "Boston", "MA",
        "Suffolk", "02101", "42.3", "-71.0", "1000", "500",
    ]


def test_bad_inputs_are_rejected_and_logged(tmp_path: Path) -> None:
    """Wrong unit, impossible date, unknown patient, exact duplicate, blank key field."""
    data_dir = tmp_path / "data"
    data_dir.mkdir()

    # P1 (valid), P2 (blank birthdate -> ingest), P3 (impossible date -> normalize)
    _write_csv(
        data_dir / "patients.csv",
        EXPECTED_COLUMNS["patients.csv"],
        [
            _patient_row("P1", "1980-05-10"),
            _patient_row("P2", ""),
            _patient_row("P3", "1980-02-30"),
        ],
    )
    # Conditions: valid diabetes for P1, unknown patient P_GHOST
    _write_csv(
        data_dir / "conditions.csv",
        EXPECTED_COLUMNS["conditions.csv"],
        [
            ["2019-01-01", "", "P1", "E1", "44054006", "Diabetes"],
            ["2019-01-01", "", "P_GHOST", "E2", "44054006", "Diabetes"],
        ],
    )
    # Medications: valid metformin for P1
    _write_csv(
        data_dir / "medications.csv",
        EXPECTED_COLUMNS["medications.csv"],
        [
            [
                "2020-01-10T08:00:00Z", "", "P1", "PAY1", "E1", "860975",
                "24 HR Metformin hydrochloride 500 MG Extended Release Oral Tablet",
                "10", "5", "1", "10", "44054006", "Diabetes",
            ]
        ],
    )
    # Observations:
    # 1) valid HbA1c in mmol/mol (48 mmol/mol -> 48/10.929 + 2.15 = 6.54% > 5.7%)
    # 2) exact duplicate of row 1
    # 3) wrong unit ('mg/dL') for HbA1c
    _write_csv(
        data_dir / "observations.csv",
        EXPECTED_COLUMNS["observations.csv"],
        [
            ["2020-02-01T09:00:00Z", "P1", "E1", "4548-4", "HbA1c", "48", "mmol/mol", "numeric"],
            ["2020-02-01T09:00:00Z", "P1", "E1", "4548-4", "HbA1c", "48", "mmol/mol", "numeric"],
            ["2020-03-01T09:00:00Z", "P1", "E1", "4548-4", "HbA1c", "150", "mg/dL", "numeric"],
        ],
    )

    out_dir = tmp_path / "out"
    receipt = run_pipeline(data_dir, out_dir=out_dir, secret_path=tmp_path / ".secret")

    # P1 meets all criteria (mmol/mol converted to ~6.54% > 5.7% after first metformin date)
    assert receipt["research_question"]["answer_count"] == 1
    assert receipt["leak_canary"] == "PASS"

    con = duckdb.connect(str(out_dir / "clinical.duckdb"), read_only=True)
    reasons = {
        (r[0], r[1]): r[2]
        for r in con.execute(
            "SELECT file_name, reason_code, COUNT(*) FROM rejects GROUP BY 1, 2"
        ).fetchall()
    }
    con.close()

    assert reasons[("patients.csv", "BLANK_KEY_FIELD")] == 1
    assert reasons[("patients.csv", "IMPOSSIBLE_DATE")] == 1
    assert reasons[("conditions.csv", "UNKNOWN_PATIENT")] == 1
    assert reasons[("observations.csv", "EXACT_DUPLICATE")] == 1
    assert reasons[("observations.csv", "UNKNOWN_UNIT")] == 1


def test_leap_day_calendar_age_boundary() -> None:
    """Feb 29 birthday turns 18 on March 1 in non-leap years, never Feb 28."""
    birth = date(2000, 2, 29)
    assert calendar_age(birth, date(2018, 2, 28)) == 17
    assert calendar_age(birth, date(2018, 3, 1)) == 18
    assert calendar_age(birth, date(2020, 2, 29)) == 20


def test_leak_canary_triggers_on_raw_pii() -> None:
    """Leak canary must fail loudly if a raw identifier appears."""
    try:
        scan_text_for_leaks("output contains 999-99-9999 here", ["999-99-9999"], "test")
        raise AssertionError("Expected LeakCanaryError")
    except LeakCanaryError:
        pass


def test_api_suppression_zero_indistinguishability_and_differencing_guard() -> None:
    """API suppresses <10, returns identical payload for 0 and 1..9, and blocks diff 1..9."""
    con = duckdb.connect(":memory:")
    con.execute(
        """
        CREATE TABLE safe_patients (
            PATIENT_TOKEN VARCHAR, GENDER VARCHAR, RACE VARCHAR,
            ETHNICITY VARCHAR, BIRTH_YEAR_APPROX INTEGER, IS_ADULT_AT_FIRST_METFORMIN BOOLEAN
        );
        CREATE TABLE safe_conditions (
            PATIENT_TOKEN VARCHAR, START_DATE DATE, STOP_DATE DATE,
            CODE VARCHAR, DESCRIPTION VARCHAR
        );
        CREATE TABLE safe_medications (
            PATIENT_TOKEN VARCHAR, START_DATE DATE, STOP_DATE DATE, CODE VARCHAR,
            GENERIC_NAME VARCHAR, IS_METFORMIN BOOLEAN
        );
        CREATE TABLE safe_observations (
            PATIENT_TOKEN VARCHAR, OBS_DATE DATE, CODE VARCHAR, DESCRIPTION VARCHAR,
            VALUE_NUM DOUBLE, UNIT_NORM VARCHAR
        );
        """
    )
    for i in range(1, 13):
        tok = f"PT_{i:03d}"
        con.execute("INSERT INTO safe_patients VALUES (?, 'F', 'w', 'n', 1980, true)", [tok])
        con.execute(
            "INSERT INTO safe_conditions VALUES "
            "(?, DATE '2020-01-01', NULL, '44054006', 'Diabetes')",
            [tok],
        )
        if i <= 11:
            con.execute(
                "INSERT INTO safe_medications VALUES "
                "(?, DATE '2020-02-01', NULL, '860975', 'metformin', true)",
                [tok],
            )
        if i == 12:
            con.execute(
                "INSERT INTO safe_observations VALUES "
                "(?, DATE '2020-03-01', '4548-4', 'HbA1c', 12.5, '%')",
                [tok],
            )

    client = TestClient(create_app(con))

    # Zero count vs single-patient count (<10) must return identical JSON
    r_zero = client.post("/query/count", json={"diagnosis_code": "00000000"}).json()
    r_one = client.post(
        "/query/count",
        json={"diagnosis_code": "44054006", "lab_code": "4548-4", "lab_gt": 12.0},
    ).json()
    assert r_zero == r_one
    assert r_zero["status"] == "suppressed"

    # Baseline allowed (12 patients)
    r_base = client.post("/query/count", json={"diagnosis_code": "44054006"}).json()
    assert r_base["status"] == "allowed" and r_base["count"] == 12

    # Pairwise differencing attack (11 patients -> diff of 1 from baseline 12)
    r_diff = client.post(
        "/query/count",
        json={"diagnosis_code": "44054006", "drug_name": "metformin"},
    ).json()
    assert r_diff["status"] == "refused"
    assert r_diff["reason"] == "differencing_guard"

    # Unknown parameter rejected
    r_bad = client.post(
        "/query/count",
        json={"diagnosis_code": "44054006", "sql": "DROP TABLE safe_patients"},
    )
    assert r_bad.status_code == 422
    con.close()
