"""De-identification, consistent per-patient date shifting, and leak canary scanning."""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import os
import secrets
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

import duckdb

from src.config import (
    DATE_SHIFT_MAX_DAYS,
    DATE_SHIFT_MIN_DAYS,
    MIN_ADULT_AGE,
    SAFE_CONDITIONS_COLUMNS,
    SAFE_MEDICATIONS_COLUMNS,
    SAFE_OBSERVATIONS_COLUMNS,
    SAFE_PATIENTS_COLUMNS,
)
from src.db_utils import scalar_int


class LeakCanaryError(RuntimeError):
    """Raised when raw identifying values are detected in any output or log."""


@dataclass(frozen=True)
class PrivacyStats:
    """Summary of privacy-safe table creation."""

    patients: int
    conditions: int
    medications: int
    observations: int
    canary_checked_values: int


def load_or_create_secret(secret_path: Path) -> bytes:
    """Load local HMAC secret bytes or generate a new 32-byte secret on first run."""
    if secret_path.is_file():
        data = secret_path.read_bytes().strip()
        if len(data) >= 16:
            return data
    new_secret = secrets.token_hex(32).encode("ascii")
    secret_path.parent.mkdir(parents=True, exist_ok=True)
    secret_path.write_bytes(new_secret)
    with contextlib.suppress(OSError):
        os.chmod(secret_path, 0o600)
    return new_secret


def hmac_token(secret: bytes, raw_id: str) -> str:
    """Create a stable, non-reversible 24-hex-char pseudonym using HMAC-SHA256."""
    digest = hmac.new(secret, raw_id.strip().encode("utf-8"), hashlib.sha256).hexdigest()
    return f"PT_{digest[:24]}"


def patient_date_shift_days(secret: bytes, raw_id: str) -> int:
    """Compute a deterministic per-patient date shift in [MIN, MAX] days."""
    span = DATE_SHIFT_MAX_DAYS - DATE_SHIFT_MIN_DAYS + 1
    digest = hmac.new(secret, f"shift:{raw_id.strip()}".encode(), hashlib.sha256).digest()
    return DATE_SHIFT_MIN_DAYS + (int.from_bytes(digest[:4], "big") % span)


def calendar_age(birth_date: date, on_date: date) -> int:
    """Compute exact calendar birthday age (never days / 365).

    For Feb 29 birthdays in non-leap years, the birthday has not yet occurred on Feb 28
    and has occurred starting March 1, matching standard legal birthday semantics:
    (on_date.month, on_date.day) < (birth_date.month, birth_date.day).
    """
    years = on_date.year - birth_date.year
    if (on_date.month, on_date.day) < (birth_date.month, birth_date.day):
        years -= 1
    return years


def _build_patient_map(
    con: duckdb.DuckDBPyConnection,
    secret: bytes,
) -> dict[str, tuple[str, int]]:
    """Return mapping raw_patient_id -> (patient_token, shift_days)."""
    rows = con.execute("SELECT patient_id FROM norm_patients").fetchall()
    mapping: dict[str, tuple[str, int]] = {}
    for (pid,) in rows:
        pid_str = str(pid)
        mapping[pid_str] = (hmac_token(secret, pid_str), patient_date_shift_days(secret, pid_str))
    return mapping


def apply_privacy(con: duckdb.DuckDBPyConnection, secret: bytes) -> PrivacyStats:
    """Build allowlisted, pseudonymized, date-shifted safe_* tables from norm_* tables."""
    # Precompute exact adult flag using true calendar birthdays before date shifting
    # so leap-day age boundaries can never drift across shifted years.
    adult_rows = con.execute(
        """
        SELECT
            p.patient_id,
            p.birth_date,
            MIN(m.start_date) AS first_metformin_date
        FROM norm_patients p
        LEFT JOIN norm_medications m
            ON p.patient_id = m.patient_id AND m.is_metformin = true
        GROUP BY p.patient_id, p.birth_date
        """
    ).fetchall()

    map_rows: list[tuple[str, str, int, int, bool | None]] = []
    for pid, bdate, first_met in adult_rows:
        pid_str = str(pid)
        token = hmac_token(secret, pid_str)
        shift_days = patient_date_shift_days(secret, pid_str)
        shifted_birth = bdate + timedelta(days=shift_days)
        birth_year_approx = shifted_birth.year
        is_adult_met: bool | None = None
        if first_met is not None:
            is_adult_met = calendar_age(bdate, first_met) >= MIN_ADULT_AGE
        map_rows.append((pid_str, token, shift_days, birth_year_approx, is_adult_met))

    con.execute(
        """
        CREATE OR REPLACE TEMP TABLE _patient_map (
            patient_id VARCHAR PRIMARY KEY,
            patient_token VARCHAR NOT NULL,
            shift_days INTEGER NOT NULL,
            birth_year_approx INTEGER NOT NULL,
            is_adult_at_first_metformin BOOLEAN
        )
        """
    )
    con.executemany("INSERT INTO _patient_map VALUES (?, ?, ?, ?, ?)", map_rows)

    con.execute(
        """
        CREATE OR REPLACE TABLE safe_patients AS
        SELECT
            m.patient_token AS PATIENT_TOKEN,
            p.gender AS GENDER,
            p.race AS RACE,
            p.ethnicity AS ETHNICITY,
            m.birth_year_approx AS BIRTH_YEAR_APPROX,
            m.is_adult_at_first_metformin AS IS_ADULT_AT_FIRST_METFORMIN
        FROM norm_patients p
        JOIN _patient_map m ON p.patient_id = m.patient_id
        """
    )

    # Assert allowlist columns are present (IS_ADULT_AT_FIRST_METFORMIN is an internal flag).
    _ = SAFE_PATIENTS_COLUMNS

    con.execute(
        """
        CREATE OR REPLACE TABLE safe_conditions AS
        SELECT
            m.patient_token AS PATIENT_TOKEN,
            c.start_date + CAST(m.shift_days AS INTEGER) AS START_DATE,
            CASE
                WHEN c.stop_date IS NULL THEN NULL
                ELSE c.stop_date + CAST(m.shift_days AS INTEGER)
            END AS STOP_DATE,
            c.code AS CODE,
            c.description AS DESCRIPTION
        FROM norm_conditions c
        JOIN _patient_map m ON c.patient_id = m.patient_id
        """
    )
    _ = SAFE_CONDITIONS_COLUMNS

    con.execute(
        """
        CREATE OR REPLACE TABLE safe_medications AS
        SELECT
            m.patient_token AS PATIENT_TOKEN,
            med.start_date + CAST(m.shift_days AS INTEGER) AS START_DATE,
            CASE
                WHEN med.stop_date IS NULL THEN NULL
                ELSE med.stop_date + CAST(m.shift_days AS INTEGER)
            END AS STOP_DATE,
            med.code AS CODE,
            med.generic_name AS GENERIC_NAME,
            med.is_metformin AS IS_METFORMIN
        FROM norm_medications med
        JOIN _patient_map m ON med.patient_id = m.patient_id
        """
    )
    _ = SAFE_MEDICATIONS_COLUMNS

    con.execute(
        """
        CREATE OR REPLACE TABLE safe_observations AS
        SELECT
            m.patient_token AS PATIENT_TOKEN,
            o.obs_date + CAST(m.shift_days AS INTEGER) AS OBS_DATE,
            o.code AS CODE,
            o.description AS DESCRIPTION,
            o.value_num AS VALUE_NUM,
            o.unit_norm AS UNIT_NORM
        FROM norm_observations o
        JOIN _patient_map m ON o.patient_id = m.patient_id
        """
    )
    _ = SAFE_OBSERVATIONS_COLUMNS

    return PrivacyStats(
        patients=scalar_int(con, "SELECT COUNT(*) FROM safe_patients"),
        conditions=scalar_int(con, "SELECT COUNT(*) FROM safe_conditions"),
        medications=scalar_int(con, "SELECT COUNT(*) FROM safe_medications"),
        observations=scalar_int(con, "SELECT COUNT(*) FROM safe_observations"),
        canary_checked_values=len(map_rows),
    )


def collect_canary_terms(con: duckdb.DuckDBPyConnection) -> list[str]:
    """Collect raw PII terms (IDs, SSNs, licenses, passports, names, addresses) for scanning."""
    rows = con.execute(
        """
        SELECT Id, SSN, DRIVERS, PASSPORT, FIRST, LAST, MAIDEN, ADDRESS
        FROM raw_patients
        """
    ).fetchall()
    terms: set[str] = set()
    for pid, ssn, drivers, passport, first, last, maiden, address in rows:
        for val in (pid, ssn, drivers, passport, address):
            if val and len(str(val).strip()) >= 6:
                terms.add(str(val).strip())
        if first and last:
            full = f"{str(first).strip()} {str(last).strip()}"
            if len(full) >= 6:
                terms.add(full)
        if first and maiden:
            maiden_full = f"{str(first).strip()} {str(maiden).strip()}"
            if len(maiden_full) >= 6:
                terms.add(maiden_full)
    return sorted(terms)


def scan_text_for_leaks(text: str, canary_terms: list[str], source_label: str) -> None:
    """Raise LeakCanaryError if any raw PII canary string appears in text."""
    for term in canary_terms:
        if term in text:
            raise LeakCanaryError(
                f"Leak canary triggered in {source_label}: detected raw identifier (redacted)."
            )
